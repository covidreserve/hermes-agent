"""Slack bot tokens a connect authenticates: ``SLACK_BOT_TOKEN`` entries plus the OAuth installs
saved in ``slack_tokens.json``."""
import json
import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# ``auth.test`` errors meaning the token itself is dead (app uninstalled, token revoked or expired,
# workspace or bot user deactivated); no retry brings it back.
REVOKED_TOKEN_ERRORS = ("account_inactive", "invalid_auth", "token_expired", "token_revoked")


@dataclass(frozen=True)
class SlackBotToken:
    """One bot token. ``saved_team_id`` is its ``slack_tokens.json`` key (empty for a
    ``SLACK_BOT_TOKEN`` entry): the only workspace name left once Slack rejects the token."""

    value: str = field(repr=False)
    saved_team_id: str = ""


def load_slack_bot_tokens(raw_token: str, *, quiet: bool) -> list[SlackBotToken]:
    """Comma-separated ``raw_token`` plus saved ``slack_tokens.json`` OAuth tokens (deduped, file
    order). ``quiet`` (standalone): no permission warning / per-token INFO; failures swallowed."""
    tokens = [SlackBotToken(t.strip()) for t in raw_token.split(",") if t.strip()]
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
        for team_id, entry in saved.items():
            tok = entry.get("token", "") if isinstance(entry, dict) else ""
            if tok and all(tok != known.value for known in tokens):
                tokens.append(SlackBotToken(tok, saved_team_id=team_id))
                if not quiet:
                    team_label = (
                        entry.get("team_name", team_id) if isinstance(entry, dict) else team_id)
                    logger.info("[Slack] Loaded saved token for workspace %s", team_label)
    except (OSError, ValueError, AttributeError) as e:  # unreadable, not JSON, or not an object
        if not quiet:
            logger.warning("[Slack] Failed to read %s: %s", tokens_file, e)
    return tokens
