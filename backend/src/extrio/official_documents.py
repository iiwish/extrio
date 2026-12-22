"""Public interface for signed document resolution."""
from extrio.adapters.documents import OfficialDocuments
from extrio.adapters.eps import resolved_title_matches
from extrio.adapters.profiles import RESOLUTION, RESOLUTION_V2, RESOLUTION_V3, profile_hosts, supports_resolution, validate_resolution

__all__ = ["RESOLUTION", "RESOLUTION_V2", "RESOLUTION_V3", "OfficialDocuments", "profile_hosts", "resolved_title_matches",
           "supports_resolution", "validate_resolution"]
