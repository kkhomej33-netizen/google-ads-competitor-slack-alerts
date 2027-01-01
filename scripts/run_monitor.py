#!/usr/bin/env python3
"""竞品 Google Ads 每日增量监测与多通道 Webhook 推送脚本（纯 Python 标准库，零外部依赖）。

调用 Apify 云端纯 HTTP Actor `kkhome/google-ads-transparency-scraper`（`onlyNewAds: true` + `domains`），
将新上线竞品广告格式化推送至 Slack / Discord / 飞书 / 钉钉；无新广告时静默退出不打扰。
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any

# Apify 目标 Actor Slug 与默认接口地址
ACTOR_SLUG = "kkhome~google-ads-transparency-scraper"
ACTOR_STORE_URL = "https://apify.com/kkhome/google-ads-transparency-scraper"
DEFAULT_APIFY_API_BASE = "https://api.apify.com/v2"

# 支持的四种群聊机器人推送通道
SUPPORTED_PLATFORMS = ("slack", "discord", "feishu", "dingtalk")

# 单次推送最多展示的广告创意明细条数，避免超长触发 Webhook 大小上限
MAX_DISPLAY_ADS = 10

# 允许的广告创意格式与常见地区校验集合
VALID_FORMATS = {"ALL", "TEXT", "IMAGE", "VIDEO"}


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    """将环境变量字符串安全解析为布尔值。"""
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _parse_int(raw: str | None, default: int, *, minimum: int = 0, maximum: int = 10000) -> int:
    """将环境变量字符串安全解析为限定区间的整数。"""
    if raw is None or not raw.strip():
        return default
    try:
        val = int(float(raw.strip()))
    except ValueError:
        return default
    return max(minimum, min(val, maximum))


def parse_domains(raw: str | None) -> list[str]:
    """解析逗号、分号或换行分隔的竞品域名列表，并自动清洗协议头、路径与重复项。"""
    if not raw:
        return []
    out: list[str] = []
    for part in re.split(r"[,;\n\r]+", raw):
        cleaned = part.strip().lower()
        if not cleaned:
            continue
        # 兼容用户误粘贴完整网址（如 https://www.shopify.com/pricing）
        if "://" in cleaned:
            cleaned = urllib.parse.urlparse(cleaned).netloc or cleaned
        cleaned = cleaned.split("/", 1)[0].split(":", 1)[0]
        if cleaned.startswith("www."):
            cleaned = cleaned[4:]
        if cleaned and "." in cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def validate_webhook_url(url: str) -> str:
    """严格校验 Webhook URL 安全性：强制 HTTPS 且拦截回环、内网、链路本地及含账密地址。"""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Webhook URL 不能为空，请在 Secrets 中配置 WEBHOOK_URL。")

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Webhook URL 必须使用 https:// 协议，当前协议为: {parsed.scheme or '空'}")

    if parsed.username or parsed.password:
        raise ValueError("Webhook URL 不允许内嵌用户名或密码凭据。")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Webhook URL 缺少合法主机名。")

    # 拦截本机域名与常见内网保留后缀，防止基础 SSRF 误配置
    blocked_hosts = {"localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal"}
    if host in blocked_hosts or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"Webhook URL 主机名不允许指向本地或内网地址: {host}")

    # 若主机名为 IP 字面量，拦截私网、回环、链路本地、多播与保留段
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise ValueError(f"Webhook URL 不允许指向私网或回环 IP: {host}")

    return cleaned


def detect_webhook_platform(webhook_url: str, configured: str = "auto") -> str:
    """根据显式配置或 Webhook 域名自动识别目标推送通道（Slack / Discord / 飞书 / 钉钉）。"""
    override = (configured or "auto").strip().lower()
    if override == "lark":
        return "feishu"
    if override in SUPPORTED_PLATFORMS:
        return override

    host = (urllib.parse.urlparse(webhook_url).hostname or "").lower()
    if "discord.com" in host or "discordapp.com" in host:
        return "discord"
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "dingtalk.com" in host:
        return "dingtalk"
    if "slack.com" in host:
        return "slack"
    # 默认回退至通用 Slack Incoming Webhook 兼容格式
    return "slack"


def build_actor_payload(
    *,
    domains: list[str],
    region: str = "US",
    ad_format: str = "ALL",
    days_back: int = 14,
    monitor_name: str = "daily-competitor-ads",
    include_creative_details: bool = False,
    enrich_landing_pages: bool = False,
    max_results: int = 50,
) -> dict[str, Any]:
    """构造与 `kkhome/google-ads-transparency-scraper` 严格对齐的增量监测入参。"""
    fmt = (ad_format or "ALL").strip().upper()
    if fmt not in VALID_FORMATS:
        fmt = "ALL"
    reg = (region or "US").strip().upper() or "US"
    clean_monitor = re.sub(r"[^A-Za-z0-9_-]", "_", (monitor_name or "daily-competitor-ads").strip())[:50]
    return {
        "domains": domains,
        "region": reg,
        "format": fmt,
        "daysBack": max(0, min(days_back, 3650)),
        "onlyNewAds": True,
        "monitorName": clean_monitor or "daily-competitor-ads",
        "includeCreativeDetails": bool(include_creative_details),
        "enrichLandingPages": bool(enrich_landing_pages),
        "maxResults": max(1, min(max_results, 10000)),
    }


def filter_new_ads(raw_items: Any) -> list[dict[str, Any]]:
    """从 Apify 数据集结果中筛选真正新上线的广告创意（剔除非字典项及 isNewAd=False 旧创意）。"""
    if not isinstance(raw_items, list):
        return []
    new_ads: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        # 严格尊重 Actor 返回的增量标记；显式为 False 时不重复告警
        if item.get("isNewAd") is False:
            continue
        creative_id = str(item.get("creativeId") or "").strip()
        if not creative_id and not item.get("adTransparencyUrl"):
            continue
        dedup_key = creative_id or str(item.get("adTransparencyUrl"))
        if dedup_key in seen_ids:
            continue
        seen_ids.add(dedup_key)
        new_ads.append(item)
    return new_ads


def summarize_new_ads(new_ads: list[dict[str, Any]], *, domains: list[str], region: str) -> dict[str, Any]:
    """统计本次新上线广告的总体概览、广告主分布、创意格式分布与落地页富化信号。"""
    by_domain: Counter[str] = Counter()
    by_format: Counter[str] = Counter()
    pixel_counts: Counter[str] = Counter()
    for ad in new_ads:
        dom = str(ad.get("advertiserDomain") or ad.get("queryTarget") or "unknown")
        fmt = str(ad.get("format") or "UNKNOWN").upper()
        by_domain[dom] += 1
        by_format[fmt] += 1
        for px in ad.get("pixelTags") or []:
            if isinstance(px, str) and px.strip():
                pixel_counts[px.strip()] += 1

    return {
        "totalNewAds": len(new_ads),
        "monitoredDomains": domains,
        "region": region,
        "generatedAtUtc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "byDomain": dict(by_domain.most_common()),
        "byFormat": dict(by_format.most_common()),
        "topPixels": [k for k, _ in pixel_counts.most_common(5)],
    }


def _short_date(iso_str: Any) -> str:
    """将 ISO-8601 时间戳截断为易读的 YYYY-MM-DD 格式。"""
    text = str(iso_str or "").strip()
    return text[:10] if len(text) >= 10 else (text or "N/A")


def _format_ad_line(ad: dict[str, Any], *, markdown_links: bool = True) -> str:
    """将单条广告创意格式化为紧凑的高信息密度摘要行。"""
    adv = str(ad.get("advertiserName") or ad.get("advertiserDomain") or ad.get("queryTarget") or "Unknown")
    dom = str(ad.get("advertiserDomain") or ad.get("queryTarget") or "-")
    fmt = str(ad.get("format") or "UNKNOWN").upper()
    reg = str(ad.get("region") or "ALL")
    first_seen = _short_date(ad.get("firstShownAt"))
    cid = str(ad.get("creativeId") or "creative")
    trans_url = str(ad.get("adTransparencyUrl") or ACTOR_STORE_URL)
    final_landing = str(ad.get("finalLandingUrl") or ad.get("landingUrl") or "").strip()
    utm_params = ad.get("utmParams") if isinstance(ad.get("utmParams"), dict) else {}
    pixels = ad.get("pixelTags") if isinstance(ad.get("pixelTags"), list) else []

    extras: list[str] = []
    if ad.get("euImpressionsMin") is not None or ad.get("euImpressionsMax") is not None:
        extras.append(f"EU DSA: {ad.get('euImpressionsMin') or 0:,}-{ad.get('euImpressionsMax') or 0:,}")
    if final_landing:
        extras.append(f"Landing: {final_landing}")
    if utm_params:
        utm_str = ", ".join(f"{k}={v}" for k, v in list(utm_params.items())[:3])
        extras.append(f"UTM: {utm_str}")
    if pixels:
        extras.append(f"Pixels: {', '.join(str(p) for p in pixels[:4])}")

    extra_suffix = f" | {' · '.join(extras)}" if extras else ""
    if markdown_links:
        return f"**[{fmt}]** `{dom}` ({adv}) · {reg} · First shown: {first_seen} · [View Ad `{cid}`]({trans_url}){extra_suffix}"
    return f"[{fmt}] {dom} ({adv}) · {reg} · First shown: {first_seen} · <{trans_url}|View Ad {cid}>{extra_suffix}"


def format_slack_payload(new_ads: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    """构造 Slack Block Kit 富文本告警卡片载荷。"""
    total = summary["totalNewAds"]
    region = summary["region"]
    format_text = ", ".join(f"{k}: {v}" for k, v in summary["byFormat"].items()) or "N/A"
    domain_text = ", ".join(f"`{k}` ({v})" for k, v in summary["byDomain"].items()) or "N/A"
    fallback_text = f"New Competitor Google Ads Detected: {total} creative(s) in {region}"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"New Competitor Google Ads ({total} New · {region})",
                "emoji": False,
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*By Domain:*\n{domain_text}"},
                {"type": "mrkdwn", "text": f"*By Format:*\n{format_text}"},
            ],
        },
        {"type": "divider"},
    ]

    for ad in new_ads[:MAX_DISPLAY_ADS]:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": _format_ad_line(ad, markdown_links=False),
                },
            }
        )

    remaining = total - MAX_DISPLAY_ADS
    footer_parts = [f"UTC: {summary['generatedAtUtc']}", f"Powered by <{ACTOR_STORE_URL}|Google Ads Transparency Scraper>"]
    if remaining > 0:
        footer_parts.insert(0, f"+{remaining} additional new creative(s) omitted")
    blocks.append(
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": " | ".join(footer_parts)}],
        }
    )
    return {"text": fallback_text, "blocks": blocks}


def format_discord_payload(new_ads: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    """构造 Discord Webhook Embed 卡片载荷（严格控制描述长度不超限）。"""
    total = summary["totalNewAds"]
    region = summary["region"]
    format_text = ", ".join(f"{k}: {v}" for k, v in summary["byFormat"].items()) or "N/A"
    domain_text = ", ".join(f"`{k}` ({v})" for k, v in summary["byDomain"].items()) or "N/A"

    lines = [f"- {_format_ad_line(ad, markdown_links=True)}" for ad in new_ads[:MAX_DISPLAY_ADS]]
    remaining = total - MAX_DISPLAY_ADS
    if remaining > 0:
        lines.append(f"\n*...and {remaining} more new creative(s) in this run.*")
    desc = "\n".join(lines)[:3800]

    return {
        "content": f"Detected **{total}** new competitor Google Ad(s) in `{region}`.",
        "embeds": [
            {
                "title": f"Competitor Google Ads Monitor ({total} New · {region})",
                "url": ACTOR_STORE_URL,
                "color": 0x2563EB,
                "description": desc,
                "fields": [
                    {"name": "Domains", "value": domain_text[:1024], "inline": True},
                    {"name": "Formats", "value": format_text[:1024], "inline": True},
                ],
                "footer": {"text": f"Noctua Google Ads Monitor · {summary['generatedAtUtc']}"},
            }
        ],
    }


def format_feishu_payload(new_ads: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    """构造飞书 / Lark 交互式卡片载荷（msg_type=interactive）。"""
    total = summary["totalNewAds"]
    region = summary["region"]
    format_text = " / ".join(f"{k}: {v}" for k, v in summary["byFormat"].items()) or "N/A"
    domain_text = ", ".join(f"{k} ({v})" for k, v in summary["byDomain"].items()) or "N/A"

    lines = [f"{idx}. {_format_ad_line(ad, markdown_links=True)}" for idx, ad in enumerate(new_ads[:MAX_DISPLAY_ADS], start=1)]
    remaining = total - MAX_DISPLAY_ADS
    if remaining > 0:
        lines.append(f"\n*另有 {remaining} 条新广告未展开，可在 Apify Dataset 查看全量明细。*")

    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**监测区域：** {region}\n**涉及竞品：** {domain_text}\n**格式分布：** {format_text}",
            },
        },
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": "\n".join(lines),
            },
        },
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": f"增量去重模式 onlyNewAds=true · {summary['generatedAtUtc']} · {ACTOR_STORE_URL}",
                }
            ],
        },
    ]

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {
                    "tag": "plain_text",
                    "content": f"竞品 Google Ads 上新告警：{total} 条新广告 ({region})",
                },
            },
            "elements": elements,
        },
    }


def format_dingtalk_payload(new_ads: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    """构造钉钉机器人 Markdown 告警消息载荷（msg_type=markdown）。"""
    total = summary["totalNewAds"]
    region = summary["region"]
    format_text = " / ".join(f"{k}: {v}" for k, v in summary["byFormat"].items()) or "N/A"
    domain_text = ", ".join(f"{k} ({v})" for k, v in summary["byDomain"].items()) or "N/A"

    body_lines = [
        f"### 竞品 Google Ads 上新告警（{total} 条 · {region}）",
        f"- **涉及竞品：** {domain_text}",
        f"- **格式分布：** {format_text}",
        "---",
    ]
    for ad in new_ads[:MAX_DISPLAY_ADS]:
        body_lines.append(f"- {_format_ad_line(ad, markdown_links=True)}")
    remaining = total - MAX_DISPLAY_ADS
    if remaining > 0:
        body_lines.append(f"\n> 另有 {remaining} 条新创意未展开。")
    body_lines.append(f"\n> 运行时间：{summary['generatedAtUtc']} · [查看数据源]({ACTOR_STORE_URL})")

    return {
        "msg_type": "markdown",
        "markdown": {
            "title": f"竞品 Google Ads 上新告警 ({total} 条)",
            "text": "\n".join(body_lines),
        },
    }


def format_webhook_payload(platform: str, new_ads: list[dict[str, Any]], summary: dict[str, Any]) -> dict[str, Any]:
    """按通道类型分发对应的原生 Webhook JSON 格式化函数。"""
    if platform == "discord":
        return format_discord_payload(new_ads, summary)
    if platform == "feishu":
        return format_feishu_payload(new_ads, summary)
    if platform == "dingtalk":
        return format_dingtalk_payload(new_ads, summary)
    return format_slack_payload(new_ads, summary)


def _post_json(url: str, payload: dict[str, Any], *, timeout: int = 30) -> tuple[int, str]:
    """使用纯标准库发送 JSON POST 请求，返回状态码与响应文本。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "noctua-google-ads-alerts/1.0",
        },
    )
    ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} 调用失败: {err_text}") from exc


def fetch_new_google_ads(
    *,
    apify_token: str,
    actor_payload: dict[str, Any],
    api_base: str = DEFAULT_APIFY_API_BASE,
    timeout: int = 180,
) -> list[dict[str, Any]]:
    """同步调用 Apify `kkhome/google-ads-transparency-scraper` 并解析增量广告列表。"""
    token = (apify_token or "").strip()
    if not token:
        raise ValueError("缺少 APIFY_TOKEN 环境变量，无法调用 Apify 数据引擎。")
    base = (api_base or DEFAULT_APIFY_API_BASE).rstrip("/")
    qs = urllib.parse.urlencode({"token": token, "memory": 256, "timeout": timeout})
    url = f"{base}/acts/{ACTOR_SLUG}/run-sync-get-dataset-items?{qs}"
    _, body = _post_json(url, actor_payload, timeout=timeout + 15)
    parsed = json.loads(body) if body.strip() else []
    return filter_new_ads(parsed)


def run_monitor(
    *,
    apify_token: str,
    webhook_url: str,
    domains: list[str],
    webhook_platform: str = "auto",
    region: str = "US",
    ad_format: str = "ALL",
    days_back: int = 14,
    monitor_name: str = "daily-competitor-ads",
    include_creative_details: bool = False,
    enrich_landing_pages: bool = False,
    max_results: int = 50,
    dry_run: bool = False,
    api_base: str = DEFAULT_APIFY_API_BASE,
    _allow_test_http: bool = False,
) -> dict[str, Any]:
    """执行完整竞品广告监测与推送管线（无新广告时严格静默，绝不发出无效告警）。"""
    if not domains:
        raise ValueError("请至少配置 1 个竞品域名（COMPETITOR_DOMAINS）。")

    # 非本地单测模式下，启动前即严格校验 Webhook HTTPS 安全性，提前暴露配置错误
    validated_webhook = webhook_url.strip()
    if not dry_run:
        if _allow_test_http:
            if not validated_webhook.startswith(("http://127.0.0.1:", "http://localhost:")):
                validated_webhook = validate_webhook_url(validated_webhook)
        else:
            validated_webhook = validate_webhook_url(validated_webhook)

    platform = detect_webhook_platform(validated_webhook, webhook_platform)
    actor_payload = build_actor_payload(
        domains=domains,
        region=region,
        ad_format=ad_format,
        days_back=days_back,
        monitor_name=monitor_name,
        include_creative_details=include_creative_details,
        enrich_landing_pages=enrich_landing_pages,
        max_results=max_results,
    )

    new_ads = fetch_new_google_ads(
        apify_token=apify_token,
        actor_payload=actor_payload,
        api_base=api_base,
    )

    # 无新上线广告时静默结束，不向群聊发送任何噪音消息
    if not new_ads:
        return {
            "status": "silent",
            "newAdsCount": 0,
            "platform": platform,
            "notified": False,
        }

    summary = summarize_new_ads(new_ads, domains=domains, region=actor_payload["region"])
    webhook_payload = format_webhook_payload(platform, new_ads, summary)

    if dry_run:
        return {
            "status": "dry_run",
            "newAdsCount": len(new_ads),
            "platform": platform,
            "notified": False,
            "payload": webhook_payload,
        }

    http_status, _ = _post_json(validated_webhook, webhook_payload, timeout=30)
    return {
        "status": "notified",
        "newAdsCount": len(new_ads),
        "platform": platform,
        "httpStatus": http_status,
        "notified": True,
    }


def main() -> int:
    """命令行与 GitHub Actions 入口函数。"""
    domains = parse_domains(os.environ.get("COMPETITOR_DOMAINS", "shopify.com"))
    dry_run = _parse_bool(os.environ.get("DRY_RUN"), False)
    try:
        result = run_monitor(
            apify_token=os.environ.get("APIFY_TOKEN", ""),
            webhook_url=os.environ.get("WEBHOOK_URL", ""),
            domains=domains,
            webhook_platform=os.environ.get("WEBHOOK_PLATFORM", "auto"),
            region=os.environ.get("ADS_REGION", "US"),
            ad_format=os.environ.get("ADS_FORMAT", "ALL"),
            days_back=_parse_int(os.environ.get("DAYS_BACK"), 14, minimum=0, maximum=3650),
            monitor_name=os.environ.get("MONITOR_NAME", "daily-competitor-ads"),
            include_creative_details=_parse_bool(os.environ.get("INCLUDE_CREATIVE_DETAILS"), False),
            enrich_landing_pages=_parse_bool(os.environ.get("ENRICH_LANDING_PAGES"), False),
            max_results=_parse_int(os.environ.get("MAX_RESULTS"), 50, minimum=1, maximum=10000),
            dry_run=dry_run,
            api_base=os.environ.get("APIFY_API_BASE", DEFAULT_APIFY_API_BASE),
        )
    except Exception as exc:
        print(f"[ERROR] Google Ads 监控执行失败: {exc}", file=sys.stderr)
        return 1

    if result["status"] == "silent":
        print(f"[OK] 未检测到新上线竞品广告（监控域名: {', '.join(domains)}），已静默跳过推送。")
    elif result["status"] == "dry_run":
        print(f"[DRY_RUN] 检测到 {result['newAdsCount']} 条新广告（目标通道: {result['platform']}），预览载荷如下：")
        print(json.dumps(result["payload"], ensure_ascii=False, indent=2))
    else:
        print(
            f"[OK] 已向 {result['platform']} 推送 {result['newAdsCount']} 条新竞品广告告警"
            f"（HTTP {result['httpStatus']}）。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
