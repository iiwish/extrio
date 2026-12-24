"""Bundle canonical repository resources in direct and sdist-derived wheels."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        resources = root / "package-resources"
        if not resources.is_dir():
            resources = root.parent
        web = resources / "web/dist"
        if (web / "index.html").is_file():
            target = "package-resources/web/dist" if self.target_name == "sdist" else "extrio/web_dist"
            for file in web.rglob("*"):
                if not file.is_file() or file.is_symlink() or file.suffix not in {
                    ".js", ".css", ".html", ".svg", ".png", ".webp", ".ico", ".woff", ".woff2",
                }:
                    continue
                build_data["force_include"][str(file)] = f"{target}/{file.relative_to(web).as_posix()}"
        if self.target_name == "sdist":
            return
        for source, target in (("docs/contracts", "contracts_data"), ("LICENSE", "LICENSE"), ("NOTICE", "NOTICE")):
            build_data["force_include"][str(resources / source)] = f"extrio/{target}"
