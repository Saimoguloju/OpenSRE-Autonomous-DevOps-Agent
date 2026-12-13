from datetime import datetime, UTC
from typing import List

from agent.state import Metric
from config import config
from monitors.base import BaseMonitor

SIMULATED_PODS = [
    {
        "name": "api-deployment-7d9f8b-xk2p",
        "namespace": "production",
        "restarts": 8,
        "status": "CrashLoopBackOff",
    },
    {
        "name": "worker-deployment-5c6d7e-mn3q",
        "namespace": "production",
        "restarts": 3,
        "status": "Running",
    },
    {
        "name": "redis-statefulset-0",
        "namespace": "production",
        "restarts": 0,
        "status": "Running",
    },
]


class KubernetesMonitor(BaseMonitor):
    name = "kubernetes"

    def __init__(self):
        self._call_count = 0  # instance variable — not shared across instances

    def poll(self) -> List[Metric]:
        alerts: List[Metric] = []
        now = datetime.now(UTC).isoformat()
        self._call_count += 1

        if config.simulation_mode:
            # Surface a crashing pod every ~8 polls
            if self._call_count % 8 == 0:
                pod = SIMULATED_PODS[0]
                if pod["status"] == "CrashLoopBackOff":
                    alerts.append(
                        Metric(
                            source="kubernetes",
                            name="pod_crash_loop",
                            value=float(pod["restarts"]),
                            threshold=5.0,
                            unit="count",
                            host=f"{pod['namespace']}/{pod['name']}",
                            timestamp=now,
                        )
                    )
        else:
            alerts.extend(self._poll_cluster(now))

        return alerts

    @staticmethod
    def _poll_cluster(now: str) -> List[Metric]:
        """Alert on containers stuck in CrashLoopBackOff past the restart threshold."""
        from tools.k8s_tools import list_all_pods

        data = list_all_pods()
        if not data:
            return []

        threshold = config.k8s_restart_threshold
        alerts: List[Metric] = []
        for pod in data.get("items", []):
            meta = pod.get("metadata", {})
            statuses = pod.get("status", {}).get("containerStatuses") or []
            crashing = [
                cs
                for cs in statuses
                if (cs.get("state", {}).get("waiting") or {}).get("reason")
                == "CrashLoopBackOff"
            ]
            if not crashing:
                continue
            restarts = max(cs.get("restartCount", 0) for cs in crashing)
            if restarts < threshold:
                continue
            alerts.append(
                Metric(
                    source="kubernetes",
                    name="pod_crash_loop",
                    value=float(restarts),
                    threshold=float(threshold),
                    unit="count",
                    host=f"{meta.get('namespace', 'default')}/{meta.get('name', '?')}",
                    timestamp=now,
                )
            )
        return alerts
