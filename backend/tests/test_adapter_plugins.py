from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from extrio import harvest
from extrio.adapters import registry
from extrio.adapters.registry import ADAPTERS, DEFAULT, AdapterPluginError, HostAdapter, load_adapter_registry
from extrio.config import Settings, get_settings
from extrio.runtime_health import deployment_digest


class Changelog(HostAdapter):
    def __init__(self):
        super().__init__("logs.example.org", static=True, truncated_title_match=lambda *args: True)


def entry(name, value):
    return SimpleNamespace(name=name, load=Mock(return_value=value))


def test_disabled_by_default_never_discovers_plugins(monkeypatch):
    monkeypatch.delenv("EXTRIO_ADAPTER_PLUGINS")
    provider = Mock(return_value=[entry("logs", Changelog)])
    monkeypatch.setattr(registry.metadata, "entry_points", provider)
    settings = Settings(_env_file=None)
    assert settings.adapter_plugins == ""
    assert settings.site_adapters().adapter_for("https://logs.example.org/") is DEFAULT
    provider.assert_not_called()


@pytest.mark.parametrize("invalid", [" ", ",", "logs,", ",logs", "logs, ,docs", "a b", "*", "docs:factory", "../logs", "a..b"])
def test_invalid_allowlist_rejected(invalid):
    with pytest.raises(ValueError, match="EXTRIO_ADAPTER_PLUGINS"):
        Settings(_env_file=None, adapter_plugins=invalid)


def test_exact_names_and_order_with_class_factory_and_instance(monkeypatch):
    monkeypatch.setenv("EXTRIO_ADAPTER_PLUGINS", " logs, docs , logs,portal ")
    settings = Settings(_env_file=None)
    assert settings.adapter_plugins == "logs,docs,portal"
    docs = HostAdapter("docs.example.org")
    ignored = entry("Logs", Changelog)
    logs = entry("logs", Changelog)
    provider = Mock(return_value=[ignored, entry("portal", lambda: HostAdapter("portal.example.org")), entry("docs", docs), logs])
    routes = load_adapter_registry(settings.adapter_plugins, entry_points=provider)
    provider.assert_called_once_with(group="extrio.site_adapters")
    ignored.load.assert_not_called()
    logs.load.assert_called_once_with()
    assert list(routes.by_host)[-3:] == ["logs.example.org", "docs.example.org", "portal.example.org"]
    assert routes.adapter_for("https://LOGS.example.org:443/latest").prefer_static_http()
    assert routes.adapter_for("https://docs.example.org/") is docs
    assert routes.adapter_for("http://portal.example.org/").host == "portal.example.org"
    for builtin in ADAPTERS:
        assert routes.adapter_for(f"https://{builtin.host}/") is builtin
    assert load_adapter_registry().adapter_for("https://logs.example.org/") is DEFAULT


def test_ambiguous_or_missing_names_fail_before_any_imports():
    good = entry("one", Changelog)
    for others, error in [([entry("Two", Changelog)], "Missing"), ([entry("two", Changelog)] * 2, "Duplicate")]:
        with pytest.raises(AdapterPluginError, match=rf"{error} .*'two'"):
            load_adapter_registry("one,two", entry_points=Mock(return_value=[good, *others]))
    good.load.assert_not_called()


def test_import_error_identifies_plugin():
    bad = entry("logs", None)
    bad.load.side_effect = ImportError("missing module")
    with pytest.raises(AdapterPluginError, match="logs.*missing module") as exc:
        load_adapter_registry("logs", entry_points=Mock(return_value=[bad]))
    assert isinstance(exc.value.__cause__, ImportError)


async def async_hook(url):
    return True


def generator_hook(url):
    yield url


@pytest.mark.parametrize(("value", "error"), [
    (object(), "host"),
    (SimpleNamespace(host="logs.example.org"), "match"),
    (HostAdapter, "host"),
    (lambda arg: Changelog(), "arg"),
    (lambda: Changelog, "instance"),
    (HostAdapter("*.example.org"), "host"),
    (HostAdapter("logs.example.org:80"), "host"),
    (HostAdapter("logs.example.org", list_issue=None), "list_issue"),
    (HostAdapter("logs.example.org", title_normalizer=async_hook), "title_normalizer"),
    (HostAdapter("logs.example.org", title_normalizer=generator_hook), "title_normalizer"),
    (HostAdapter("logs.example.org", truncated_title_match=lambda url: True), "truncated_title_match"),
    (HostAdapter("logs.example.org", resolver_factory=lambda *args: None), "resolver_factory"),
    (HostAdapter("logs.example.org", static="false"), "static"),
])
def test_bad_protocol_or_factory_fails_closed(value, error):
    with pytest.raises(AdapterPluginError, match=f"logs.*{error}"):
        load_adapter_registry("logs", entry_points=Mock(return_value=[entry("logs", value)]))


def test_protocol_includes_keyword_only_profile():
    class BadResolver(Changelog):
        def detail_resolver(self, network, url, write):
            return None

    with pytest.raises(AdapterPluginError, match="logs.*detail_resolver"):
        load_adapter_registry("logs", entry_points=Mock(return_value=[entry("logs", BadResolver)]))


@pytest.mark.parametrize("name", ["ccgp", "csg", "eps", "hospital", ADAPTERS[0].host])
def test_builtin_names_reserved_before_import(name):
    ep = entry(name, Changelog)
    with pytest.raises(AdapterPluginError, match="reserved"):
        load_adapter_registry(name, entry_points=Mock(return_value=[ep]))
    ep.load.assert_not_called()


def test_conflicting_identity_or_host_rejected():
    class Alias(Changelog):
        name = "logs"

    for value, error in [
        (Alias, "name must match"),
        (Changelog, "conflicts"),
        (HostAdapter(ADAPTERS[0].host), "conflicts"),
        (HostAdapter(ADAPTERS[0].host.upper()), "lowercase"),
        (HostAdapter(ADAPTERS[0].host + "."), "hostname"),
    ]:
        provider = Mock(return_value=[entry("logs", Changelog), entry("other", value)])
        with pytest.raises(AdapterPluginError, match=f"other.*{error}"):
            load_adapter_registry("logs,other", entry_points=provider)


def test_match_can_only_narrow_the_declared_host():
    class Broad(Changelog):
        def match(self, url):
            return not url.endswith("/skip")

    routes = load_adapter_registry("logs", entry_points=Mock(return_value=[entry("logs", Broad)]))
    assert routes.adapter_for("https://logs.example.org/skip") is DEFAULT
    assert routes.adapter_for("https://logs.example.org.other/") is DEFAULT
    assert routes.adapter_for(f"https://{ADAPTERS[0].host}/") is ADAPTERS[0]


def test_real_entry_point_reaches_harvest_and_is_scoped_to_settings(tmp_path, monkeypatch):
    dist = tmp_path / "sample_ext-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: sample-ext\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text(f"[extrio.site_adapters]\nsample_ext = {__name__}:Changelog\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    settings = get_settings().model_copy(update={"adapter_plugins": "sample_ext"})
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    url = "https://logs.example.org/notes"
    assert isinstance(registry.adapter_for(url), Changelog)
    assert registry.adapter_for(url) is registry.adapter_for(url)
    assert harvest.publisher_truncated_title_match(url, "", "", "", "", {})
    disabled = settings.model_copy(update={"adapter_plugins": ""})
    assert deployment_digest(settings) != deployment_digest(disabled)
    assert disabled.site_adapters().adapter_for(url) is DEFAULT


@pytest.mark.parametrize(("plugins", "error"), [
    ([], "Missing"),
    ([Changelog, Changelog], "Duplicate"),
    ([HostAdapter(ADAPTERS[0].host)], "conflicts"),
    ([HostAdapter("logs.example.org", list_request=None)], "list_request"),
])
def test_api_and_worker_reject_bad_configuration_before_starting(monkeypatch, plugins, error):
    from extrio import app, worker

    settings = Settings(_env_file=None, adapter_plugins="logs")
    monkeypatch.setattr(app, "settings", settings)
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(registry.metadata, "entry_points", Mock(return_value=[entry("logs", value) for value in plugins]))
    with pytest.raises(AdapterPluginError, match=error):
        app.initialize_api(app.app)
    with pytest.raises(AdapterPluginError, match=error):
        worker.Worker()
