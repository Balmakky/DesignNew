"""Role constants for org-level RBAC.

Two roles for v1:

  Owner   — can create / edit / delete projects, manage members,
            see audit log, oversight on every member's sessions in
            an org's projects.
  Member  — uses the platform: signs in, sees the org's KB and
            project list, creates their own sessions in any project,
            edits their own findings / RFIs / chats. Cannot create
            new projects or invite members.

The role lives on the Membership row (one per user-org pair). The
dev stub creates an Owner; production signup makes the first user
in a new org an Owner; invites default to Member.
"""

from __future__ import annotations

from typing import Final

ROLE_OWNER: Final[str] = "owner"
ROLE_MEMBER: Final[str] = "member"

ALL_ROLES: Final[frozenset[str]] = frozenset({ROLE_OWNER, ROLE_MEMBER})


def is_valid_role(role: str) -> bool:
    return role in ALL_ROLES
