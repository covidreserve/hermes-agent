"""Slack bot tokens a connect authenticates: ``SLACK_BOT_TOKEN`` entries plus the OAuth installs
saved in ``slack_tokens.json``."""
import json
import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# ``auth.test`` errors meaning the token itself is dead (app uninstalled, token revoked or expired,
# workspace or bot user deactivated); no retry brings it back.
REVOKED_TOKEN_ERRORS = frozenset({"account_inactive", "invalid_auth", "token_expired", "token_revoked"})


@dataclass(frozen=True)
class SlackBotToken:
    """One bot token. ``origin`` names where it was configured (saved team id or position in
    ``SLACK_BOT_TOKEN``): the only workspace name left once Slack rejects the token."""

    value: str = field(repr=False)
    origin: str


def load_slack_bot_tokens(raw_token: str, *, quiet: bool) -> list[SlackBotToken]:
    """Comma-separated ``raw_token`` plus saved ``slack_tokens.json`` OAuth tokens (deduped, file
    order). ``quiet`` (standalone): no permission warning / per-token INFO; failures swallowed."""
    env_values = [t.strip() for t in raw_token.split(",") if t.strip()]
    tokens = [SlackBotToken(value, origin=f"SLACK_BOT_TOKEN entry {position}")
              for position, value in enumerate(env_values, start=1)]
    try:
        from hermes_constants import get_hermes_home
        tokens_file = get_hermes_home() / "slack_tokens.json"
        present = tokens_file.exists()
    except Exception:
        if quiet:
            return tokens
        raise
    if not present:
        return tokens
    try:
        if not quiet:
            # File holds plaintext bot tokens; warn if group/world-readable.
            from utils import warn_if_credential_file_broadly_readable
            warn_if_credential_file_broadly_readable(tokens_file, label="[Slack]", log=logger)
        saved = json.loads(tokens_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:  # unreadable or not JSON
        if not quiet:
            logger.warning("[Slack] Failed to read %s: %s", tokens_file, e)
        return tokens
    if not isinstance(saved, dict):
        if not quiet:
            logger.warning("[Slack] Ignoring %s: expected a JSON object of team ids", tokens_file)
        return tokens
    for team_id, entry in saved.items():
        tok = entry.get("token") if isinstance(entry, dict) else None
        if not isinstance(tok, str) or not tok or any(tok == known.value for known in tokens):
            continue
        tokens.append(SlackBotToken(tok, origin=f"team {team_id}"))
        if not quiet:
            logger.info("[Slack] Loaded saved token for workspace %s", entry.get("team_name", team_id))
    return tokens
