# Site adapter plugins

An adapter customizes how Extrio reads one exact host. External adapters are
disabled by default. With `EXTRIO_ADAPTER_PLUGINS=`, Extrio skips entry point
discovery entirely. Installing a package alone does not enable it.

## Example package

Create a directory named `acme-changelog` next to the Extrio checkout. This
example prefers static HTTP for a release notes portal and checks list responses.

`acme-changelog/pyproject.toml`

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "acme-changelog"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = ["extrio-backend==1.0.0rc4"]

[project.entry-points."extrio.site_adapters"]
acme_changelog = "acme_changelog:adapter"
```

`acme-changelog/acme_changelog/__init__.py`

```python
from extrio.adapters.registry import HostAdapter
from extrio.source_network import SourceNetworkError


def validate_list(url: str, html: str) -> None:
    if 'id="release-notes"' not in html:
        raise SourceNetworkError("release_notes_missing")


adapter = HostAdapter(
    host="releases.example.org",
    static=True,
    list_response_validator=validate_list,
)
```

## Install and enable

Run these commands from the Extrio checkout with the backend environment synced.

```sh
uv pip install --python backend/.venv/bin/python -e ../acme-changelog
export EXTRIO_ADAPTER_PLUGINS=acme_changelog
backend/.venv/bin/python -c 'from extrio.adapters.registry import adapter_for; print(adapter_for("https://releases.example.org/").host)'
```

The check prints `releases.example.org`. Install the same reviewed package and
set the same variable for both `extrio-api` and `extrio-worker`. Restart both
processes after changes. The `extrio` CLI calls the API and needs no plugin.

## Registration rules

- Allow only trusted packages. Plugins run Python code with the permissions of
  the backend process. The allowlist selects entry point names, not publishers.
- Names are case-sensitive. Separate them with commas, as in
  `acme_changelog,my_portal`. Extrio trims each name and keeps its first occurrence.
  Use ASCII letters, digits and underscores with optional internal dots or hyphens.
  Empty entries, wildcards and internal spaces are invalid.
- Export a [SiteAdapter](../backend/src/extrio/adapters/registry.py) instance,
  a no-argument class or a synchronous no-argument factory returning an instance.
  `HostAdapter` supplies defaults for all hooks. If present, `name` must equal
  the entry point name. Use one lowercase ASCII hostname without a port or final
  dot. Only requests for that host reach the adapter's `match(url)` predicate.
- Extrio registers built-ins first, then plugins in allowlist order. Missing or
  duplicate entry points, load errors, incompatible hooks, reserved names and
  duplicate hosts stop startup. To disable all plugins, clear the variable and
  restart both processes.
