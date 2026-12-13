import json
import logging
import subprocess
from typing import List, Optional

from config import config

logger = logging.getLogger(__name__)


def _kubectl(args: List[str]) -> str:
    """Run a kubectl command and return stdout.

    Every command passes the safety guardrail here, at the execution boundary,
    so no caller can bypass it (e.g. touching a system namespace).
    """
    from agent.guardrails import RemediationGuardrail

    cmd_str = "kubectl " + " ".join(args)
    is_safe, reason = RemediationGuardrail.validate_command(cmd_str)
    if not is_safe:
        logger.warning("Guardrail blocked '%s': %s", cmd_str, reason)
        return f"BLOCKED BY SAFETY GUARDRAIL: {reason}"

    if config.simulation_mode:
        logger.info("[SIMULATION] %s", cmd_str)
        return f"[SIMULATION] {cmd_str} → OK"
    try:
        result = subprocess.run(
            ["kubectl"] + args, capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return f"kubectl error: {result.stderr.strip()}"
        return result.stdout.strip()
    except FileNotFoundError:
        return "kubectl not found — install kubectl or enable SIMULATION_MODE=true"
    except subprocess.TimeoutExpired:
        return "kubectl timed out"


def restart_pod(pod_name: str, namespace: str = "production") -> str:
    # A normal (graceful) delete; the owning controller recreates the pod.
    # Note: --grace-period=0 is rejected by kubectl unless --force is also set.
    result = _kubectl(["delete", "pod", pod_name, "-n", namespace])
    return f"Restarted pod {namespace}/{pod_name}: {result}"


def scale_deployment(
    deployment: str, replicas: int, namespace: str = "production"
) -> str:
    result = _kubectl(
        ["scale", "deployment", deployment, f"--replicas={replicas}", "-n", namespace]
    )
    return f"Scaled {namespace}/{deployment} to {replicas} replicas: {result}"


def get_pod_logs(pod_name: str, namespace: str = "production", tail: int = 50) -> str:
    return _kubectl(["logs", pod_name, "-n", namespace, f"--tail={tail}"])


def get_pods(namespace: str = "production") -> str:
    return _kubectl(["get", "pods", "-n", namespace, "-o", "wide"])


def rollout_restart(deployment: str, namespace: str = "production") -> str:
    result = _kubectl(
        ["rollout", "restart", f"deployment/{deployment}", "-n", namespace]
    )
    return f"Rollout restart of {namespace}/{deployment}: {result}"


def list_all_pods() -> Optional[dict]:
    """Return ``kubectl get pods -A -o json`` parsed, or None on failure.

    Read-only, used by the real-mode Kubernetes monitor.
    """
    try:
        result = subprocess.run(
            ["kubectl", "get", "pods", "--all-namespaces", "-o", "json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        logger.error("kubectl get pods failed: %s", e)
        return None
    if result.returncode != 0:
        logger.error("kubectl get pods failed: %s", result.stderr.strip())
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        logger.error("Could not parse kubectl JSON output: %s", e)
        return None
