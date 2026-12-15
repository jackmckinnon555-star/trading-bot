"""Federated sync — peer-side foundation (P.43 Phase 0).

This package will eventually host the full federation client (hub
WebSocket sync, outbox/inbox, conflict resolution, code-patch
propagation — see `~/.claude/plans/p44-federation-full.md`).

Phase 0 ships only the pieces that are useful on their own and
change ZERO runtime behavior — solo mode is the default and is
identical to today:

  * `identity`                — instance_id + operator user_id.
  * `federated_action_catalog`— the FEDERATED / NEVER_FEDERATED audit
                                action contract the future hub relay
                                gates on.

There is no hub, no transport, and no sync in Phase 0.
"""
