"""竞品 Google Ads 每日增量监控 GitHub Action 离线单元测试套件。

全量覆盖：
1. Webhook URL HTTPS 与防内网/回环安全校验；
2. Slack / Discord / 飞书 / 钉钉四通道自动识别与载荷格式化；
3. 空结果与仅旧创意（isNewAd=False）静默不推送校验；
4. 基于本地临时 HTTP 桩的端到端离线运行（含 DRY_RUN）及工作流 YAML 完整性校验。
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

# 确保可直接导入同仓 scripts/run_monitor.py
REPO_DIR = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_monitor  # 动态路径加载监控主脚本

SAMPLE_ADS: list[dict[str, Any]] = [
    {
        "creativeId": "CR00502162491007041537",
        "advertiserId": "AR01625195283841286145",
        "advertiserName": "Shopify Inc.",
        "advertiserDomain": "shopify.com",
        "format": "TEXT",
        "region": "US",
        "firstShownAt": "2026-12-30T08:00:00Z",
        "lastShownAt": "2027-01-01T04:00:00Z",
        "adTransparencyUrl": "https://adstransparency.google.com/advertiser/AR01625195283841286145/creative/CR00502162491007041537?region=US",
        "isNewAd": True,
        "finalLandingUrl": "https://www.shopify.com/free-trial",
        "utmParams": {"utm_source": "google", "utm_campaign": "brand_q1"},
        "pixelTags": ["Google Tag Manager", "Shopify Web Pixels"],
        "queryTarget": "shopify.com",
    },
    {
        "creativeId": "CR00998877665544332211",
        "advertiserId": "AR01998877665544332211",
        "advertiserName": "Nike, Inc.",
        "advertiserDomain": "nike.com",
        "format": "VIDEO",
        "region": "DE",
        "firstShownAt": "2026-12-31T10:00:00Z",
        "lastShownAt": "2027-01-01T02:00:00Z",
        "euImpressionsMin": 10000,
        "euImpressionsMax": 50000,
        "adTransparencyUrl": "https://adstransparency.google.com/advertiser/AR01998877665544332211/creative/CR00998877665544332211?region=DE",
        "isNewAd": True,
        "queryTarget": "nike.com",
    },
]


def test_parse_domains_cleans_urls_and_deduplicates() -> None:
    """验证域名解析自动剥离协议、www 与路径并去重。"""
    parsed = run_monitor.parse_domains("https://www.Shopify.com/pricing, nike.com\nSHOPIFY.COM; invalid_no_dot")
    assert parsed == ["shopify.com", "nike.com"]


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://hooks.slack.com/services/T123/B456/secret789",
        "https://discord.com/api/webhooks/123456/abcdef",
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc-123",
        "https://open.larksuite.com/open-apis/bot/v2/hook/abc-123",
        "https://oapi.dingtalk.com/robot/send?access_token=abc123",
    ],
)
def test_validate_webhook_url_accepts_safe_https(valid_url: str) -> None:
    """验证四大平台标准 HTTPS Webhook URL 均可通过校验。"""
    assert run_monitor.validate_webhook_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://hooks.slack.com/services/T1/B2/X3",
        "file:///etc/passwd",
        "https://localhost/webhook",
        "https://127.0.0.1/webhook",
        "https://10.0.0.8/webhook",
        "https://192.168.1.5/webhook",
        "https://169.254.169.254/latest/meta-data",
        "https://user:pass@hooks.slack.com/services/T1/B2/X3",
        "https://internal.local/hook",
        "not-a-url",
    ],
)
def test_validate_webhook_url_rejects_unsafe_urls(bad_url: str) -> None:
    """验证非 HTTPS、含账密、本地回环及私网/元数据地址均会被严格拦截。"""
    with pytest.raises(ValueError):
        run_monitor.validate_webhook_url(bad_url)


def test_detect_webhook_platform_auto_and_override() -> None:
    """验证四通道域名自动识别及显式覆盖逻辑。"""
    assert run_monitor.detect_webhook_platform("https://hooks.slack.com/services/a/b/c") == "slack"
    assert run_monitor.detect_webhook_platform("https://discord.com/api/webhooks/1/2") == "discord"
    assert run_monitor.detect_webhook_platform("https://open.feishu.cn/open-apis/bot/v2/hook/1") == "feishu"
    assert run_monitor.detect_webhook_platform("https://open.larksuite.com/open-apis/bot/v2/hook/1") == "feishu"
    assert run_monitor.detect_webhook_platform("https://oapi.dingtalk.com/robot/send?access_token=1") == "dingtalk"
    assert run_monitor.detect_webhook_platform("https://example.com/custom", "lark") == "feishu"
    assert run_monitor.detect_webhook_platform("https://example.com/custom", "dingtalk") == "dingtalk"


def test_four_channel_payload_formatting() -> None:
    """验证 Slack / Discord / 飞书 / 钉钉四通道告警格式结构完整且包含核心广告字段。"""
    summary = run_monitor.summarize_new_ads(SAMPLE_ADS, domains=["shopify.com", "nike.com"], region="US")
    assert summary["totalNewAds"] == 2
    assert summary["byFormat"] == {"TEXT": 1, "VIDEO": 1}

    # 1. Slack Block Kit 校验
    slack_payload = run_monitor.format_webhook_payload("slack", SAMPLE_ADS, summary)
    assert "blocks" in slack_payload and slack_payload["blocks"][0]["type"] == "header"
    slack_dump = json.dumps(slack_payload, ensure_ascii=False)
    assert "CR00502162491007041537" in slack_dump
    assert "utm_campaign=brand_q1" in slack_dump
    assert "EU DSA: 10,000-50,000" in slack_dump

    # 2. Discord Embeds 校验
    discord_payload = run_monitor.format_webhook_payload("discord", SAMPLE_ADS, summary)
    assert len(discord_payload["embeds"]) == 1
    assert "shopify.com" in discord_payload["embeds"][0]["description"]
    assert "nike.com" in discord_payload["embeds"][0]["description"]

    # 3. 飞书 Interactive 卡片校验
    feishu_payload = run_monitor.format_webhook_payload("feishu", SAMPLE_ADS, summary)
    assert feishu_payload["msg_type"] == "interactive"
    assert feishu_payload["card"]["header"]["template"] == "blue"
    feishu_dump = json.dumps(feishu_payload, ensure_ascii=False)
    assert "CR00502162491007041537" in feishu_dump
    assert "竞品 Google Ads 上新告警" in feishu_dump

    # 4. 钉钉 Markdown 校验
    dingtalk_payload = run_monitor.format_webhook_payload("dingtalk", SAMPLE_ADS, summary)
    assert dingtalk_payload["msg_type"] == "markdown"
    assert "shopify.com" in dingtalk_payload["markdown"]["text"]
    assert "VIDEO" in dingtalk_payload["markdown"]["text"]


def test_filter_new_ads_skips_old_and_duplicates() -> None:
    """验证 isNewAd=False 的旧广告与重复 creativeId 均被过滤，不触发重复告警。"""
    raw = [
        {"creativeId": "CR1", "isNewAd": False, "adTransparencyUrl": "https://example.com/1"},
        {"creativeId": "CR2", "isNewAd": True, "adTransparencyUrl": "https://example.com/2"},
        {"creativeId": "CR2", "isNewAd": True, "adTransparencyUrl": "https://example.com/2"},
    ]
    filtered = run_monitor.filter_new_ads(raw)
    assert len(filtered) == 1
    assert filtered[0]["creativeId"] == "CR2"


def test_end_to_end_mock_apify_silent_and_four_webhooks() -> None:
    """端到端离线 Mock 测试：验证空结果静默、非空结果推送至四通道以及 DRY_RUN 不发请求。"""
    apify_requests: list[dict[str, Any]] = []
    webhook_requests: list[dict[str, Any]] = []
    mock_state: dict[str, Any] = {"items": []}

    class _MockServerHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # 覆盖标准库 HTTP POST 回调方法
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            if "/acts/kkhome~google-ads-transparency-scraper/run-sync-get-dataset-items" in self.path:
                apify_requests.append({"path": self.path, "body": body})
                out = json.dumps(mock_state["items"]).encode("utf-8")
            elif self.path.startswith("/webhook/"):
                webhook_requests.append({"path": self.path, "body": body})
                out = json.dumps({"ok": True}).encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    srv = HTTPServer(("127.0.0.1", 0), _MockServerHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base_api = f"http://127.0.0.1:{port}/v2"
        hook_url = f"http://127.0.0.1:{port}/webhook/test"

        # 1. 空数据集 -> 严格静默，Webhook 接收数必须为 0
        mock_state["items"] = []
        res_empty = run_monitor.run_monitor(
            apify_token="mock_token",
            webhook_url=hook_url,
            domains=["shopify.com", "nike.com"],
            webhook_platform="slack",
            api_base=base_api,
            _allow_test_http=True,
        )
        assert res_empty["status"] == "silent"
        assert res_empty["notified"] is False
        assert len(webhook_requests) == 0
        assert apify_requests[-1]["body"]["onlyNewAds"] is True
        assert apify_requests[-1]["body"]["domains"] == ["shopify.com", "nike.com"]

        # 2. 全部为旧广告（isNewAd=False）-> 同样静默不打扰
        mock_state["items"] = [{**SAMPLE_ADS[0], "isNewAd": False}]
        res_old = run_monitor.run_monitor(
            apify_token="mock_token",
            webhook_url=hook_url,
            domains=["shopify.com"],
            webhook_platform="feishu",
            api_base=base_api,
            _allow_test_http=True,
        )
        assert res_old["status"] == "silent"
        assert len(webhook_requests) == 0

        # 3. 存在新广告 -> 依次验证四通道真实收到对应原生载荷
        mock_state["items"] = SAMPLE_ADS
        for plat in ("slack", "discord", "feishu", "dingtalk"):
            res = run_monitor.run_monitor(
                apify_token="mock_token",
                webhook_url=hook_url,
                domains=["shopify.com", "nike.com"],
                webhook_platform=plat,
                api_base=base_api,
                _allow_test_http=True,
            )
            assert res["status"] == "notified"
            assert res["notified"] is True
            assert res["newAdsCount"] == 2
            assert res["platform"] == plat

        assert len(webhook_requests) == 4
        assert "blocks" in webhook_requests[0]["body"]
        assert "embeds" in webhook_requests[1]["body"]
        assert webhook_requests[2]["body"]["msg_type"] == "interactive"
        assert webhook_requests[3]["body"]["msg_type"] == "markdown"

        # 4. DRY_RUN 模式 -> 生成载荷但不发送任何 HTTP Webhook 请求
        before_count = len(webhook_requests)
        res_dry = run_monitor.run_monitor(
            apify_token="mock_token",
            webhook_url="",
            domains=["shopify.com"],
            webhook_platform="slack",
            dry_run=True,
            api_base=base_api,
        )
        assert res_dry["status"] == "dry_run"
        assert res_dry["notified"] is False
        assert "blocks" in res_dry["payload"]
        assert len(webhook_requests) == before_count
    finally:
        srv.shutdown()
        srv.server_close()


def test_workflow_yaml_and_repo_files_integrity() -> None:
    """验证 GitHub Actions 工作流文件、.env.example、LICENSE 与 README 关键锚点齐全。"""
    wf = (REPO_DIR / ".github" / "workflows" / "daily-ads-monitor.yml").read_text(encoding="utf-8")
    assert "schedule:" in wf
    assert "workflow_dispatch:" in wf
    assert "secrets.APIFY_TOKEN" in wf
    assert "secrets.WEBHOOK_URL" in wf
    assert "python3 scripts/run_monitor.py" in wf

    readme = (REPO_DIR / "README.md").read_text(encoding="utf-8")
    assert "APIFY_AFFILIATE_ANCHOR" in readme
    assert "3-ad preview" in readme
    assert "kkhome/google-ads-transparency-scraper" in readme
    assert (REPO_DIR / "LICENSE").exists()
    assert (REPO_DIR / ".env.example").exists()


def test_cli_rejects_insecure_http_webhook() -> None:
    """验证通过命令行入口运行脚本时，传入非 HTTPS 的 Webhook 会安全失败并返回非零退出码。"""
    env = dict(os.environ)
    env.update(
        {
            "APIFY_TOKEN": "mock_token",
            "WEBHOOK_URL": "http://hooks.slack.com/services/T1/B2/X3",
            "COMPETITOR_DOMAINS": "shopify.com",
            "DRY_RUN": "false",
        }
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run_monitor.py")],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 1
    assert "https://" in proc.stderr
