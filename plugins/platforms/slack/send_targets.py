"""send_message declarations for the Slack ``PlatformEntry`` (kept out of the adapter module)."""

import logging
import re
import time

from gateway.platforms.send_targets import StandaloneSendPolicy

logger = logging.getLogger(__name__)

# Slack conversation IDs: C (public), G (private/group), D (DM); uppercase alnum, 9+ chars. User IDs
# (U...) become ``user:U...`` and are opened as D... conversations first (posting straight to a U/W
# id fails); ``@handle`` -> ``user_name:...`` resolves via users.list.
_SEND_TARGET_RE = re.compile(r"^\s*([CGD][A-Z0-9]{8,})\s*$")
_SEND_USER_ID_RE = re.compile(r"^\s*(U[A-Z0-9]{8,})\s*$")
_SEND_USER_NAME_RE = re.compile(r"^\s*@([A-Za-z0-9._-]{1,80})\s*$")
_SEND_MENTION_RE = re.compile(r"^\s*<@(U[A-Z0-9]{8,})(?:\|[^>]+)?>\s*$")
# Session-derived Slack thread targets use "<conversation_id>:<thread_ts>".
_SEND_THREAD_TARGET_RE = re.compile(r"^\s*([CGD][A-Z0-9]{8,}):([^\s:]+)\s*$")
# (regex, chat_id template, thread comes from group 2) — thread form before bare id.
_SEND_FORMS = ((_SEND_THREAD_TARGET_RE, "{}", True), (_SEND_TARGET_RE, "{}", False),
               (_SEND_USER_ID_RE, "user:{}", False), (_SEND_MENTION_RE, "user:{}", False),
               (_SEND_USER_NAME_RE, "user_name:{}", False))


SLACK_DM_THREAD_MAX_AGE_SECONDS = 3 * 86400


def slack_dm_thread_expired(chat_id, thread_id, now=None) -> bool:
    """True for a Slack DM thread whose parent message is older than 3 days: sends go top-level in
    that DM instead, so the reader sees them. The thread ts is the parent's Unix time."""
    if not (str(chat_id or "").startswith("D") and thread_id):
        return False
    try:
        started = float(thread_id)
    except (TypeError, ValueError):
        return False
    return (now if now is not None else time.time()) - started > SLACK_DM_THREAD_MAX_AGE_SECONDS


def _parse_send_target(ref):
    parsed = next(((template.format(m.group(1)), m.group(2) if has_thread else None)
                   for regex, template, has_thread in _SEND_FORMS if (m := regex.fullmatch(ref))), None)
    if parsed and slack_dm_thread_expired(*parsed):
        logger.info("Slack DM thread %s is older than 3 days; sending top-level in %s", parsed[1], parsed[0])
        return parsed[0], None
    return parsed


SEND_ENTRY_KWARGS = {
    "target_ref_syntax_fn": _parse_send_target,
    # Media goes through files_upload_v2 in the standalone sender.
    "standalone_send": StandaloneSendPolicy(label="Slack", media=True, captionable=True,
                                            empty_list_between_chunks=True),
}
