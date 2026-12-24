import json
import re
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RC2_COMMIT = "cd60804a60aaa7bbbcbd4a07ec7a3738b0699c75"
RC3_COMMIT = "4f3929202d65601ced4ace3656eb726c64287459"


def test_rc3_snapshot_does_not_clear_unpublished_dependency_security_fixes() -> None:
    for name in ("v1.0-rc.3.md", "v1.0.0.md"):
        document = (ROOT / "docs/releases" / name).read_text()
        assert "CVE-2026-112940" in document
        assert "CVE-2026-115572" in document
        assert "CVE-2026-115580" in document
        assert "CVE-2026-115585" in document
        assert "依赖安全修复不包含在已发布 RC3 中" in document
        assert "filelock 4.2.1" in document and "pypdf 6.21.4" in document
        assert "2026-10-23" in document and "2026-10-26" in document


def test_product_contract_defers_scope_and_ux_policy_to_ssot() -> None:
    product_contract = (ROOT / "docs/product-contract.md").read_text()
    ssot = (ROOT / "docs/SSOT.md").read_text()

    assert "| 文档版本 | `v0.47.0` |" in product_contract
    assert "| 文档版本 | `v0.47.0` |" in ssot
    assert "| 对应产品版本 | `v1.0.0`（`Released`） |" in product_contract
    assert "| 对应产品版本 | `v1.0.0`（`Released`） |" in ssot
    assert "| 产品需求 | [`product-contract.md`](./product-contract.md) | `v0.47.0` |" in ssot
    assert "v0.6" not in product_contract

    ssot_owned_sections = (
        "## 1.0 交付范围",
        "## 运营状态与处理入口",
        "## 体验设计评审",
        "## 自托管可靠性",
        "## 自适应网页证据",
        "## 核心操作上下文",
        "## 来源生命周期与所属需求",
        "## 数据查询与导出",
        "## 字段版本与受控迁移",
        "## 单前端实现边界",
        "## 3. 产品定义",
        "### 概览看板时间范围",
    )
    for heading in ssot_owned_sections:
        assert heading in ssot
        assert heading not in product_contract


def test_current_contracts_distinguish_published_rc_from_unpublished_stable() -> None:
    for path in (
        "docs/SSOT.md",
        "docs/product-contract.md",
        "docs/frontend-prototype.md",
        "docs/releases/v0.2-acceptance.md",
    ):
        document = (ROOT / path).read_text()
        assert "`v1.0.0`（`Released`）" in document
        assert "`Released`" in document
        assert "`v1.0.0`（未发布）" not in document
        assert "`Needs_Review`" not in document
        assert "v1.0.0.md" in document
        assert "`v1.0.0-rc.1`（未发布）" not in document
        assert re.search(r"已发布.*v1\.0\.0-rc\.3", document)
        assert RC3_COMMIT in document
        assert "v1.0.0-rc.3" in document
        assert "v1.0-rc.3.md" in document
        assert "准备中" not in document
        assert "本轮修复尚未发布" not in document
        assert "既有实例未升级" in document
        assert "不部署生产或启用来源调度" in document
        assert "测试候选版草稿" not in document
        assert "暂缓发布" not in document

    rc = (ROOT / "docs/releases/v1.0-rc.1.md").read_text()
    assert "https://github.com/iiwish/extrio/releases/tag/v1.0.0-rc.1" in rc
    assert "c2fc06f420c31aaf5bbbea53332ef4af2b48804e" in rc
    for run_id in ("36315751225", "36315751207", "36316015065"):
        assert f"https://github.com/iiwish/extrio/actions/runs/{run_id}" in rc


def test_stable_handoff_covers_all_acceptance_items_and_preserves_release_gates() -> None:
    handoff = (ROOT / "docs/releases/v1.0.0.md").read_text()
    matrix = handoff.split("## 当前验收矩阵", 1)[1].split("## 正式版验证、边界与发布步骤", 1)[0]
    assert set(re.findall(r"\bP\d{2}\b", matrix)) == {f"P{number:02}" for number in range(1, 33)}
    assert "状态：`Released`，`v1.0.0`" in handoff
    assert "RC 风险接受不等于稳定版风险接受" in handoff
    assert "72 小时观测" in handoff
    assert "不计为通过" in handoff
    assert "用户已明确授权发布正式版 `v1.0.0`" in handoff
    assert RC3_COMMIT in handoff
    assert "已发布" in handoff and "v1.0.0-rc.3" in handoff
    assert "本轮修复尚未发布" not in handoff
    assert "既有实例未升级" in handoff
    assert "不构成历史或新增高危风险接受" in handoff
    assert "不修改既有 RC 标签、制品或历史冻结证据" in handoff
    assert "[RC2 发布记录](v1.0-rc.2.md)" in handoff
    assert 'v1.0-rc.2.md' in handoff
    assert "准备中" not in handoff
    assert "v1.0-rc.3.md" in handoff
    assert "双架构制品" in handoff


def test_release_status_preserves_frozen_rc2_without_promoting_rc3_to_stable() -> None:
    handoff = (ROOT / "docs/releases/v1.0.0.md").read_text()
    assert "0 CRITICAL / 0 HIGH / 30 MEDIUM / 16 LOW" in handoff
    assert "无补丁 NLTK" not in handoff
    assert "安全决策待完成：NLTK" not in handoff
    assert "当前68条高等级记录" not in handoff
    assert "2026-10-21" in handoff

    rc2 = (ROOT / "docs/releases/v1.0-rc.2.md").read_text()
    assert RC2_COMMIT in rc2
    assert "已发布" in rc2 and "预发布版" in rc2
    for run_id in ("39564528241", "39564528254", "39564627060", "39565800203"):
        assert f"https://github.com/iiwish/extrio/actions/runs/{run_id}" in rc2
    assert "本轮修复尚未发布" in rc2
    assert "既有实例未升级" in rc2

    for path in ("README.md", "README.zh-CN.md", "ROADMAP.md"):
        document = (ROOT / path).read_text()
        assert "v1.0.0-rc.3" in document
        assert "docs/releases/v1.0-rc.3.md" in document
        assert RC3_COMMIT in document
        if path == "ROADMAP.md":
            assert "published prerelease" in document
        else:
            assert "RC3_Prerelease" in document
        assert "crawl4ai-setup" not in document
        assert "Status-Public_Alpha" not in document


def test_manifest_generator_tracks_unpublished_stable_handoff_without_mutating_input() -> None:
    generator = runpy.run_path(str(ROOT / "scripts/update-docset-manifest.py"))
    current = json.loads((ROOT / "docs/releases/v0.2-docset-manifest.json").read_text())
    original = json.dumps(current, sort_keys=True)
    expected = generator["expected_manifest"](current)

    assert json.dumps(current, sort_keys=True) == original
    assert expected["productVersion"] == "v1.0.0"
    entries = expected["authoritativeFiles"]
    stable_entries = [entry for entry in entries if entry["path"] == "docs/releases/v1.0.0.md"]
    assert len(stable_entries) == 1
    assert len(stable_entries[0]["sha256"]) == 64
    rc3_entries = [entry for entry in entries if entry["path"] == "docs/releases/v1.0-rc.3.md"]
    assert len(rc3_entries) == 1
    assert rc3_entries[0]["version"] == "v1.0.0-rc.3"
    assert len(rc3_entries[0]["sha256"]) == 64
    assert generator["expected_manifest"](expected) == expected


def test_rc3_publication_preserves_exact_artifact_and_scope_boundaries() -> None:
    rc3 = (ROOT / "docs/releases/v1.0-rc.3.md").read_text()
    assert "状态：已发布 `v1.0.0-rc.3` 预发布版" in rc3
    assert "准备中" not in rc3
    assert RC3_COMMIT in rc3
    assert "19:33:33" in rc3
    assert "1.0.0rc3" in rc3 and "1.0.0-rc.3" in rc3
    assert "schema 014" in rc3
    assert "HIGH/CRITICAL" in rc3 and "未修复项" in rc3
    assert "MEDIUM/LOW" in rc3
    assert "签名" in rc3 and "provenance" in rc3
    assert "release-verification.json" in rc3 and "vulnerability-inventory.json" in rc3
    assert "security-assessment.json" in rc3
    assert "验证快照为 2026-10-23" in rc3
    assert "2026-10-26" in rc3
    assert "三份附件已公开，并已重新下载核对 SHA256" in rc3
    assert "附件上传及重新下载哈希核对待完成" not in rc3
    asset_base = "https://github.com/iiwish/extrio/releases/download/v1.0.0-rc.3"
    for name, sha256 in {
        "release-verification.json": "6f65c98b764ec31242058aa3c058ad574557e0cfdfaa94c35847b2397dfcf6eb",
        "vulnerability-inventory.json": "2b507fccf2aa2f5a3b1e17ade455f6cc80dca23b0961c920fc1fa672ad8fab5f",
        "security-assessment.json": "8beffd3cb70ab0c89015d068d692708f5738e6afe7c948468a77d6bc3e933121",
    }.items():
        assert f"| [{name}]({asset_base}/{name}) | `{sha256}` |" in rc3
    handoff = (ROOT / "docs/releases/v1.0.0.md").read_text()
    assert "回执附件已公开并完成重新下载哈希核对" in handoff
    assert "回执附件上传和重新下载哈希核对待完成" not in handoff
    assert "回执附件上传及下载哈希核对待完成" not in handoff
    for run_id in ("39936649256", "39936649414", "39936691181", "39938028391"):
        assert f"https://github.com/iiwish/extrio/actions/runs/{run_id}" in rc3
    assert "1523" in rc3 and "286" in rc3 and "258" in rc3
    assert "发布摘要安装平台为 `linux/arm64`" in rc3
    assert "不表示两架构各执行两库安装" in rc3
    assert "c35097886b6640f725c60686a4d9050b8db0885a8888cb2bb876e5ff2c66f10c" in rc3
    assert "9c477c019548d08b67d1f9e90faa3908af82e9132d7d86b16cb58a2b9076abb5" in rc3
    upgrade = (ROOT / "docs/releases/v0.7-upgrade.md").read_text()
    assert "[RC3 release record](v1.0-rc.3.md)" in upgrade
    assert "public verification attachments are published" in upgrade
    assert "downloaded again to verify their SHA256 hashes" in upgrade
    assert "public verification attachments await disclosure approval" not in upgrade
    assert "do not replace independent signature and provenance verification" in upgrade
    assert "digests verified from its Release attachment" not in upgrade
    for image in ("backend", "web"):
        published = re.findall(rf"\| `ghcr\.io/iiwish/extrio-{image}` \| `(sha256:[0-9a-f]{{64}})` \|", rc3)
        executable = re.findall(
            rf"EXTRIO_{image.upper()}_IMAGE='ghcr\.io/iiwish/extrio-{image}@(sha256:[0-9a-f]{{64}})'", upgrade
        )
        assert len(published) == 1
        assert executable == published
    assert "bash scripts/verify-compose.sh --image-only" in upgrade
    assert "CVE-2026-88648" in rc3
    assert "7.4" in rc3 and "3.7" in rc3 and "fix deferred" in rc3
    assert "106" in rc3 and "1364" in rc3
    assert "68" in rc3 and "生产规则" in rc3
    assert "Needs_Review" in rc3
    assert "不部署" in rc3 and "不启用来源调度" in rc3
    assert "零付费模型" in rc3 and "不写现有业务库" in rc3
