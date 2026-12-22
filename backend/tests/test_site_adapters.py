from extrio.adapters.normalization import corroborated_project_key, project_key
from extrio.adapters.registry import adapter_for, redirect_upgrade


def test_unknown_host_gets_no_publisher_privileges():
    url = "https://czzx.fudan.edu.cn.example.org/_redirect"
    target = "http://www.ccgp.gov.cn/cggg/zygg/gkzb/202610/t20261015_27500601.htm"
    assert not adapter_for(url).prefer_static_http()
    assert redirect_upgrade(url, target) is None
    assert not adapter_for(url).archive_hosts(url)
    assert not adapter_for(url).verified_empty(url, "")


def test_project_normalization_preserves_identity():
    normalize = adapter_for("https://ztb.xmu.edu.cn/cghw/index.chtml").title_normalizer
    assert normalize("检测仪和分析仪采购信息（第二次）") == normalize("检测仪及分析仪")
    assert normalize("检测仪和分析仪") != normalize("检测仪及测试仪")
    assert project_key("甲、乙设备", rules=((r"、", "及"),)) == "甲及乙设备"
    assert corroborated_project_key("实验大楼设备", "实验新大楼设备") == "实验新大楼设备"
    assert corroborated_project_key("实验大楼设备", "教学新大楼设备") != "教学新大楼设备"
