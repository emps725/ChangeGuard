"""Authorization for model calls. Member 3 owns consent; this module only checks it.

Member 3 supplies a ``ConsentSource``. It is asked again before every request,
fallback included, so an expiry or a withdrawal stops whatever has not yet been
sent. A request already in flight cannot be recalled.

The presence of API keys or configured providers is never authorization.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated, Protocol

from pydantic import AwareDatetime, Field

from backend.ai.contracts import AnalysisIdentity, Contract

Name = Annotated[str, Field(min_length=1)]


class ConsentGrant(Contract):
    """One user's permission, for one analysis and the providers it names."""

    analysis_id: Name
    repository_id: Name
    base_commit: Name
    target_commit: Name
    providers: tuple[Name, ...]  # every provider that may receive data
    expires_at: AwareDatetime
    revoked: Annotated[bool, Field(strict=True)] = False


class ConsentSource(Protocol):
    def current(self, identity: AnalysisIdentity) -> ConsentGrant | None:
        """The grant as it stands now; None if there is none."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def authorized(
    source: ConsentSource,
    identity: AnalysisIdentity,
    provider: str,
    now: Callable[[], datetime] = utc_now,
) -> bool | None:
    """True only for a valid, live grant. None means it could not be checked."""
    try:
        grant = source.current(identity)
        if type(grant) is not ConsentGrant:
            return False
        # Revalidate: model_construct and model_copy skip validation.
        grant = ConsentGrant.model_validate(grant.model_dump(warnings=False))
    except ValueError:  # an invalid grant
        return False
    except Exception:
        return None
    try:
        bound = all(
            getattr(grant, name) == getattr(identity, name)
            for name in ("analysis_id", "repository_id", "base_commit", "target_commit")
        )
        return (
            bound
            and not grant.revoked
            and provider in grant.providers
            and now() < grant.expires_at
        )
    except Exception:  # an unusable clock proves nothing
        return None
