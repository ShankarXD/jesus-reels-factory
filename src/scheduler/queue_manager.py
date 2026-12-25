"""How many Reels are waiting, and which state a new one enters."""
MODES = {"auto": "ready", "approval": "awaiting_approval", "queue_only": "held"}


def publish_mode(repo, cfg) -> str:
    mode = repo.get_setting("publish_mode") or cfg["publishing.mode"]
    return mode if mode in MODES else "approval"      # an unknown value must never publish by accident


def entry_status(repo, cfg) -> str:
    return MODES[publish_mode(repo, cfg)]


def missing(repo, cfg) -> int:
    return max(0, cfg["queue.target_ready"] - repo.backlog())
