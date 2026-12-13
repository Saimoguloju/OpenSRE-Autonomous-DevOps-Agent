import os
from dataclasses import dataclass, field


@dataclass
class Config:
    # ── LLM provider selection ───────────────────────────────────────────────
    # Which backend powers root-cause analysis, self-critique, and post-mortems.
    # One of: "anthropic" (default), "openai" (or OpenAI-compatible), "google".
    llm_provider: str = field(
        default_factory=lambda: os.getenv("LLM_PROVIDER", "anthropic")
    )

    # ── Anthropic (default provider) ─────────────────────────────────────────
    anthropic_api_key: str = field(
        default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", "")
    )
    # OPENSRE_MODEL is kept for backward compatibility; it is the Anthropic model.
    model: str = field(
        default_factory=lambda: os.getenv("OPENSRE_MODEL", "claude-sonnet-5-5")
    )

    # ── OpenAI / OpenAI-compatible (optional) ────────────────────────────────
    # base_url lets you target Azure OpenAI, Groq, Together, OpenRouter, or a
    # local Ollama / vLLM server that speaks the OpenAI Chat Completions API.
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    openai_model: str = field(
        default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    )
    openai_base_url: str = field(
        default_factory=lambda: os.getenv("OPENAI_BASE_URL", "")
    )

    # ── Google Gemini (optional) ─────────────────────────────────────────────
    google_api_key: str = field(
        default_factory=lambda: os.getenv("GOOGLE_API_KEY")
        or os.getenv("GEMINI_API_KEY", "")
    )
    google_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    )

    # ── Slack (optional) ────────────────────────────────────────────────────
    slack_bot_token: str = field(
        default_factory=lambda: os.getenv("SLACK_BOT_TOKEN", "")
    )
    slack_app_token: str = field(
        default_factory=lambda: os.getenv("SLACK_APP_TOKEN", "")
    )
    slack_alert_channel: str = field(
        default_factory=lambda: os.getenv("SLACK_ALERT_CHANNEL", "#incidents")
    )

    # ── Telegram (optional) ─────────────────────────────────────────────────
    # Get bot token from @BotFather on Telegram
    telegram_bot_token: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "")
    )
    # The chat_id where alerts will be sent (group, channel, or personal chat)
    telegram_chat_id: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", "")
    )

    # ── Discord (optional) ──────────────────────────────────────────────────
    # Channel → Edit → Integrations → Webhooks → New Webhook → Copy URL
    discord_webhook_url: str = field(
        default_factory=lambda: os.getenv("DISCORD_WEBHOOK_URL", "")
    )

    # ── WhatsApp via Twilio (optional) ──────────────────────────────────────
    # Sign up at twilio.com — sandbox is free for testing
    twilio_account_sid: str = field(
        default_factory=lambda: os.getenv("TWILIO_ACCOUNT_SID", "")
    )
    twilio_auth_token: str = field(
        default_factory=lambda: os.getenv("TWILIO_AUTH_TOKEN", "")
    )
    # Twilio sandbox number (default) or your approved WhatsApp Business number
    twilio_whatsapp_from: str = field(
        default_factory=lambda: os.getenv(
            "TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886"
        )
    )
    # Comma-separated WhatsApp numbers to alert e.g. "whatsapp:+91XXXXXXXXXX,whatsapp:+1XXXXXXXXXX"
    whatsapp_alert_numbers: str = field(
        default_factory=lambda: os.getenv("WHATSAPP_ALERT_NUMBERS", "")
    )

    # ── Approval authorization (optional but strongly recommended) ──────────
    # Comma-separated IDs allowed to press Fix It / Ignore. Empty = anyone who
    # can see the alert may decide (a warning is logged at startup).
    #   Slack:    member IDs, e.g. "U012ABCDEF,U034GHIJKL"
    #   Telegram: numeric user IDs, e.g. "123456789,987654321"
    slack_approver_ids_raw: str = field(
        default_factory=lambda: os.getenv("SLACK_APPROVER_IDS", "")
    )
    telegram_approver_ids_raw: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_APPROVER_IDS", "")
    )

    # ── Remediation targets ─────────────────────────────────────────────────
    # Host CPU/memory alerts are remediated against this Kubernetes deployment.
    remediation_deployment: str = field(
        default_factory=lambda: os.getenv("REMEDIATION_DEPLOYMENT", "api-deployment")
    )
    remediation_namespace: str = field(
        default_factory=lambda: os.getenv("REMEDIATION_NAMESPACE", "production")
    )
    cpu_scale_replicas: int = field(
        default_factory=lambda: int(os.getenv("CPU_SCALE_REPLICAS", "3"))
    )

    # ── Monitor thresholds ──────────────────────────────────────────────────
    cpu_threshold_pct: float = field(
        default_factory=lambda: float(os.getenv("CPU_THRESHOLD_PCT", "85"))
    )
    memory_threshold_pct: float = field(
        default_factory=lambda: float(os.getenv("MEMORY_THRESHOLD_PCT", "90"))
    )
    slow_query_threshold_ms: int = field(
        default_factory=lambda: int(os.getenv("SLOW_QUERY_THRESHOLD_MS", "500"))
    )
    poll_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("POLL_INTERVAL_SECONDS", "30"))
    )
    # Container restarts (while in CrashLoopBackOff) before a pod alert fires.
    k8s_restart_threshold: int = field(
        default_factory=lambda: int(os.getenv("K8S_RESTART_THRESHOLD", "5"))
    )

    # ── Alert deduplication ─────────────────────────────────────────────────
    # Suppress repeated alerts for the same metric+host for this many seconds
    alert_cooldown_seconds: int = field(
        default_factory=lambda: int(os.getenv("ALERT_COOLDOWN_SECONDS", "300"))
    )

    # ── Autonomous remediation ──────────────────────────────────────────────
    # When False (the default), EVERY incident waits for explicit human approval
    # before any action is taken — the safest posture. Set AUTO_REMEDIATE=true to
    # let the agent auto-execute fixes for non-critical, high-confidence incidents
    # while running in simulation mode (handy for demos and CI).
    auto_remediate: bool = field(
        default_factory=lambda: os.getenv("AUTO_REMEDIATE", "false").lower() == "true"
    )
    # Minimum self-critique confidence score (0-100) required before the agent is
    # allowed to act without a human. Low-confidence analyses always escalate.
    auto_approve_min_confidence: int = field(
        default_factory=lambda: int(os.getenv("AUTO_APPROVE_MIN_CONFIDENCE", "80"))
    )

    # ── Storage ─────────────────────────────────────────────────────────────
    db_path: str = field(
        default_factory=lambda: os.getenv("OPENSRE_DB_PATH", "opensre_incidents.db")
    )
    # PostgreSQL URL — only needed when SIMULATION_MODE=false and using real DB tools
    # Example: postgresql://user:password@localhost:5432/mydb
    db_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    # Where generated post-mortem Markdown files are written.
    post_mortem_dir: str = field(
        default_factory=lambda: os.getenv("POST_MORTEM_DIR", "post_mortems")
    )

    # ── Metrics / health server ─────────────────────────────────────────────
    # Defaults to localhost; the Docker image sets METRICS_HOST=0.0.0.0 so
    # Prometheus can scrape it from another container.
    metrics_host: str = field(
        default_factory=lambda: os.getenv("METRICS_HOST", "127.0.0.1")
    )
    metrics_port: int = field(
        default_factory=lambda: int(os.getenv("METRICS_PORT", "8000"))
    )

    # ── AWS (optional) ──────────────────────────────────────────────────────
    aws_region: str = field(
        default_factory=lambda: os.getenv("AWS_REGION", "us-east-1")
    )
    aws_access_key_id: str = field(
        default_factory=lambda: os.getenv("AWS_ACCESS_KEY_ID", "")
    )
    aws_secret_access_key: str = field(
        default_factory=lambda: os.getenv("AWS_SECRET_ACCESS_KEY", "")
    )

    # ── Simulation mode — runs without real AWS/K8s/DB ──────────────────────
    simulation_mode: bool = field(
        default_factory=lambda: os.getenv("SIMULATION_MODE", "true").lower() == "true"
    )

    def validate(self):
        # Require the API key for whichever LLM provider is selected.
        provider = (self.llm_provider or "anthropic").strip().lower()
        if provider in ("anthropic", "claude"):
            if not self.anthropic_api_key:
                raise ValueError(
                    "ANTHROPIC_API_KEY is required for LLM_PROVIDER=anthropic. "
                    "Set it in your .env file."
                )
        elif provider in ("openai", "openai-compatible", "azure", "groq", "ollama"):
            if not self.openai_api_key:
                raise ValueError(
                    "OPENAI_API_KEY is required for LLM_PROVIDER=openai. "
                    "Set it in your .env file (use any non-empty value for local "
                    "OpenAI-compatible servers that don't check keys)."
                )
        elif provider in ("google", "gemini"):
            if not self.google_api_key:
                raise ValueError(
                    "GOOGLE_API_KEY (or GEMINI_API_KEY) is required for "
                    "LLM_PROVIDER=google. Set it in your .env file."
                )
        else:
            raise ValueError(
                f"Unknown LLM_PROVIDER '{self.llm_provider}'. "
                "Valid options: anthropic, openai, google."
            )

        import logging

        log = logging.getLogger("opensre.config")

        # Warn if no notification channel is configured
        has_slack = bool(self.slack_bot_token)
        has_telegram = bool(self.telegram_bot_token and self.telegram_chat_id)
        has_whatsapp = bool(self.twilio_account_sid and self.whatsapp_alert_numbers)
        has_discord = bool(self.discord_webhook_url)

        if not (has_slack or has_telegram or has_whatsapp or has_discord):
            # Console fallback is still available — just warn, don't fail
            log.warning(
                "No notification channel configured (Slack/Telegram/WhatsApp/Discord). "
                "Alerts will print to console only."
            )

        # Interactive approvals without an allowlist let anyone who can see the
        # alert trigger remediation.
        if has_slack and not self.slack_approver_ids:
            log.warning(
                "SLACK_APPROVER_IDS is empty — any Slack user who can see the alert "
                "can approve remediation."
            )
        if has_telegram and not self.telegram_approver_ids:
            log.warning(
                "TELEGRAM_APPROVER_IDS is empty — any member of the Telegram chat "
                "can approve remediation."
            )

        if not self.simulation_mode and not self.db_url:
            # Kubernetes/host monitoring works without a database; only the
            # PostgreSQL monitor + remediation need it.
            log.warning(
                "DATABASE_URL is not set — the PostgreSQL slow-query monitor is "
                "disabled. Example: postgresql://user:password@localhost:5432/mydb"
            )

    @property
    def database_monitoring_enabled(self) -> bool:
        return self.simulation_mode or bool(self.db_url)

    @property
    def active_model(self) -> str:
        """The model id of the currently selected LLM provider (for logging)."""
        provider = (self.llm_provider or "anthropic").strip().lower()
        if provider in ("openai", "openai-compatible", "azure", "groq", "ollama"):
            return self.openai_model
        if provider in ("google", "gemini"):
            return self.google_model
        return self.model

    @property
    def whatsapp_recipients(self) -> list[str]:
        """Return list of WhatsApp 'whatsapp:+XXXX' strings."""
        if not self.whatsapp_alert_numbers:
            return []
        return _split_csv(self.whatsapp_alert_numbers)

    @property
    def slack_approver_ids(self) -> list[str]:
        return _split_csv(self.slack_approver_ids_raw)

    @property
    def telegram_approver_ids(self) -> list[str]:
        return _split_csv(self.telegram_approver_ids_raw)


def _split_csv(value: str) -> list[str]:
    """Split a comma-separated env value into trimmed, non-empty items."""
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


config = Config()
