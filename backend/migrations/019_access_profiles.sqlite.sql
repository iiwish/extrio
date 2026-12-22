CREATE TABLE access_profiles (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL CHECK (version > 0),
    secret_state TEXT NOT NULL CHECK (secret_state IN ('missing','configured','expired','disabled')),
    disabled_at TEXT,
    created_by_user_id TEXT NOT NULL REFERENCES auth_users(id),
    updated_at TEXT NOT NULL
);
CREATE TABLE access_profile_versions (
    profile_id TEXT NOT NULL REFERENCES access_profiles(id),
    version INTEGER NOT NULL CHECK (version > 0),
    name TEXT NOT NULL,
    auth_type TEXT NOT NULL CHECK (auth_type IN ('bearer','api_key_header','basic','cookie_session')),
    allowed_origins_json TEXT NOT NULL,
    allowed_path_prefixes_json TEXT NOT NULL,
    injection_spec_json TEXT NOT NULL,
    auth_probe_json TEXT NOT NULL,
    model_exposure TEXT NOT NULL DEFAULT 'deny' CHECK (model_exposure IN ('deny','redacted_samples')),
    PRIMARY KEY (profile_id, version)
);
CREATE TABLE access_profile_secrets (
    profile_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    generation INTEGER NOT NULL CHECK (generation > 0),
    secret_encrypted TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    rotated_at TEXT NOT NULL,
    rotated_by_user_id TEXT NOT NULL REFERENCES auth_users(id),
    FOREIGN KEY (profile_id, version) REFERENCES access_profile_versions(profile_id, version)
);
CREATE TRIGGER access_version_no_update BEFORE UPDATE ON access_profile_versions
BEGIN SELECT RAISE(ABORT, 'access_profile_versions are immutable'); END;
CREATE TRIGGER access_version_no_delete BEFORE DELETE ON access_profile_versions
BEGIN SELECT RAISE(ABORT, 'access_profile_versions are immutable'); END;
