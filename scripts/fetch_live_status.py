#!/usr/bin/env python3
"""
Fetch live Changbaishan official meteorological alerts (NMC),
Tianchi 2189m summit gusts/snowfall/visibility open-probability forecast (Open-Meteo),
and Changbaishan Government Tourism official notices (changbaishan.gov.cn).
Stdlib-only so GitHub Actions runs in ~2-5s with zero dependencies.
"""
import json
import os
import re
import ssl
import urllib.request
from datetime import datetime, timezone, timedelta

BJ_TZ = timezone(timedelta(hours=8))
OUT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "live-status.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def http_get_text(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")


def http_get_json(url: str, timeout: int = 12):
    return json.loads(http_get_text(url, timeout=timeout))


def clean_val(v):
    if v is None:
        return ""
    s = str(v).strip()
    return "" if s in ("9999", "9999.0", "null", "None", "-") else s


def kmh_to_beaufort(kmh: float) -> int:
    edges = [1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118]
    for i, e in enumerate(edges):
        if kmh < e:
            return i
    return 12


def fetch_nmc_stations():
    targets = [
        {"key": "donggang", "code": "VVKCO", "label": "东岗站（长白山西景区/松江河）", "role": "西坡核心气象站"},
        {"key": "erdao", "code": "jeQFa", "label": "二道站（长白山北景区/二道白河）", "role": "北坡核心气象站"},
        {"key": "shenyang", "code": "xasvS", "label": "沈阳站（沈阳市区）", "role": "返程与滑雪参考"},
    ]
    stations = []
    alerts = []
    for t in targets:
        url = f"http://www.nmc.cn/rest/weather?stationid={t['code']}"
        try:
            res = http_get_json(url, timeout=10)
            data = res.get("data") or {}
            real = data.get("real") or {}
            weather = real.get("weather") or {}
            wind = real.get("wind") or {}
            warn = real.get("warn") or {}
            predict = (data.get("predict") or {}).get("detail") or []

            warn_alert = clean_val(warn.get("alert"))
            warn_content = clean_val(warn.get("issuecontent"))
            if warn_alert or warn_content:
                alerts.append({
                    "station_key": t["key"],
                    "station_label": t["label"],
                    "title": warn_alert or f"{clean_val(warn.get('signaltype'))}{clean_val(warn.get('signallevel'))}预警",
                    "signal_type": clean_val(warn.get("signaltype")),
                    "signal_level": clean_val(warn.get("signallevel")),
                    "content": warn_content,
                    "guide": clean_val(warn.get("fmeans")),
                    "url": ("http://www.nmc.cn" + warn["url"]) if clean_val(warn.get("url")).startswith("/") else "",
                })

            days = []
            for d in predict[:7]:
                day_p = d.get("day") or {}
                night_p = d.get("night") or {}
                days.append({
                    "date": d.get("date", ""),
                    "day_weather": clean_val((day_p.get("weather") or {}).get("info")),
                    "day_temp": clean_val((day_p.get("weather") or {}).get("temperature")),
                    "day_wind": clean_val((day_p.get("wind") or {}).get("power")),
                    "night_weather": clean_val((night_p.get("weather") or {}).get("info")),
                    "night_temp": clean_val((night_p.get("weather") or {}).get("temperature")),
                })

            stations.append({
                "key": t["key"],
                "label": t["label"],
                "role": t["role"],
                "publish_time": clean_val(real.get("publish_time")),
                "temp": clean_val(weather.get("temperature")),
                "weather": clean_val(weather.get("info")),
                "wind_dir": clean_val(wind.get("direct")),
                "wind_power": clean_val(wind.get("power")),
                "days": days,
            })
        except Exception as exc:
            stations.append({
                "key": t["key"],
                "label": t["label"],
                "role": t["role"],
                "error": str(exc)[:120],
                "days": [],
            })
    return stations, alerts


def compute_open_probability(day_gust_max, day_wind_max, snow_24h, day_snow, low_cloud_avg, vis_min_km):
    """
    Transparent heuristic model estimating Tianchi summit opening likelihood
    based on daytime (08:00-16:00) gusts, sustained wind, snowfall accumulation, and visibility.
    NOT official announcement; serves as 3-5 day trend radar.
    """
    score = 88
    reasons = []

    # 1. Daytime wind gusts (primary winter closure trigger at 2189m+)
    if day_gust_max >= 75:
        score -= 48
        reasons.append(f"白天瞬时阵风 {round(day_gust_max)}km/h ({kmh_to_beaufort(day_gust_max)}级·极高风险)")
    elif day_gust_max >= 62:
        score -= 34
        reasons.append(f"白天瞬时阵风 {round(day_gust_max)}km/h ({kmh_to_beaufort(day_gust_max)}级·大风)")
    elif day_gust_max >= 50:
        score -= 18
        reasons.append(f"白天阵风 {round(day_gust_max)}km/h ({kmh_to_beaufort(day_gust_max)}级)")

    # 2. Sustained wind
    if day_wind_max >= 39:
        score -= 18
        reasons.append(f"持续风力达 {kmh_to_beaufort(day_wind_max)}级")
    elif day_wind_max >= 29:
        score -= 8

    # 3. Snowfall (road snowdrift/ice closes snowmobile & mountain shuttle)
    if snow_24h >= 5.0:
        score -= 36
        reasons.append(f"全天降雪 {snow_24h:.1f}cm (中大雪易封路)")
    elif snow_24h >= 2.0:
        score -= 22
        reasons.append(f"降雪 {snow_24h:.1f}cm (雪路风险)")
    elif snow_24h >= 0.5:
        score -= 10
        reasons.append(f"小雪 {snow_24h:.1f}cm")

    if day_snow >= 1.5 and snow_24h < 5.0:
        score -= 10
        reasons.append("游览时段持续飘雪")

    # 4. Low cloud / fog visibility
    if vis_min_km < 1.5:
        score -= 10
        reasons.append(f"低能见度 ({vis_min_km:.1f}km·易起雾)")
    elif low_cloud_avg >= 75:
        score -= 6
        reasons.append("低云偏厚(易遮天池)")

    west_prob = max(8, min(92, round(score)))
    # North slope shuttle cars typically handle slightly rougher snow/wind than west slope snowmobiles/exposed ridge
    north_prob = max(12, min(95, round(west_prob + 10)))

    if not reasons:
        reasons.append("风雪较温和，视野相对有利")

    if west_prob >= 65:
        level = "high"
        tag = "🟢 较利开放窗口"
    elif west_prob >= 40:
        level = "mid"
        tag = "🟡 摇摆观望日"
    else:
        level = "low"
        tag = "🔴 关闭风险极高"

    return {
        "west_prob": west_prob,
        "north_prob": north_prob,
        "level": level,
        "tag": tag,
        "reasons": reasons,
    }


def fetch_tianchi_and_cities():
    # Fetch Tianchi summit detailed hourly + daily, plus CBS base & Shenyang daily
    tianchi_url = (
        "https://api.open-meteo.com/v1/forecast"
        "?latitude=42.005&longitude=128.042"
        "&current=temperature_2m,wind_speed_10m,wind_gusts_10m,weather_code"
        "&hourly=temperature_2m,wind_speed_10m,wind_gusts_10m,snowfall,cloud_cover_low,visibility,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_gusts_10m_max,snowfall_sum"
        "&timezone=Asia%2FShanghai&forecast_days=10"
    )
    cities_url = (
        "https://api.open-meteo.com/v1/forecast"
        "?latitude=42.182,41.817&longitude=127.514,123.436"
        "&current=temperature_2m,wind_speed_10m,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,wind_speed_10m_max,snowfall_sum"
        "&timezone=Asia%2FShanghai&forecast_days=10"
    )
    t_data = http_get_json(tianchi_url, timeout=12)
    c_data = http_get_json(cities_url, timeout=12)
    if not isinstance(c_data, list):
        c_data = [c_data]

    hourly = t_data.get("hourly") or {}
    h_times = hourly.get("time") or []
    daily = t_data.get("daily") or {}
    d_times = daily.get("time") or []

    # Group hourly indices by date
    by_date = {}
    for idx, ts in enumerate(h_times):
        day_str, hm = ts.split("T")
        hour = int(hm.split(":")[0])
        by_date.setdefault(day_str, []).append((hour, idx))

    day_forecasts = []
    for i, day_str in enumerate(d_times):
        entries = by_date.get(day_str, [])
        daytime = [(hr, idx) for hr, idx in entries if 8 <= hr <= 16]
        if not daytime:
            daytime = entries

        def h_vals(field, subset):
            arr = hourly.get(field) or []
            return [arr[idx] for _, idx in subset if idx < len(arr) and arr[idx] is not None]

        dt_gusts = h_vals("wind_gusts_10m", daytime)
        dt_winds = h_vals("wind_speed_10m", daytime)
        dt_snow = h_vals("snowfall", daytime)
        dt_cloud = h_vals("cloud_cover_low", daytime)
        dt_vis = h_vals("visibility", daytime)

        day_gust_max = max(dt_gusts) if dt_gusts else float((daily.get("wind_gusts_10m_max") or [0])[i] or 0)
        day_wind_max = max(dt_winds) if dt_winds else float((daily.get("wind_speed_10m_max") or [0])[i] or 0)
        day_snow_sum = sum(dt_snow) if dt_snow else 0.0
        snow_24h = float((daily.get("snowfall_sum") or [0])[i] or 0)
        low_cloud_avg = (sum(dt_cloud) / len(dt_cloud)) if dt_cloud else 50.0
        vis_min_km = (min(dt_vis) / 1000.0) if dt_vis else 10.0

        prob = compute_open_probability(
            day_gust_max, day_wind_max, snow_24h, day_snow_sum, low_cloud_avg, vis_min_km
        )

        # Build 4 daytime slot summaries: 09:00, 11:00, 13:00, 15:00 (sunset snowmobile!)
        slots = []
        for target_h in (9, 11, 13, 15):
            match = [idx for hr, idx in entries if hr == target_h]
            if match:
                idx = match[0]
                g = float((hourly.get("wind_gusts_10m") or [0])[idx] or 0)
                w = float((hourly.get("wind_speed_10m") or [0])[idx] or 0)
                sn = float((hourly.get("snowfall") or [0])[idx] or 0)
                tp = float((hourly.get("temperature_2m") or [0])[idx] or 0)
                slots.append({
                    "hour": f"{target_h:02d}:00",
                    "temp": round(tp),
                    "wind_lv": kmh_to_beaufort(w),
                    "gust_kmh": round(g),
                    "gust_lv": kmh_to_beaufort(g),
                    "snow_cm": round(sn, 2),
                })

        day_forecasts.append({
            "date": day_str,
            "weather_code": (daily.get("weather_code") or [0])[i],
            "temp_min": round(float((daily.get("temperature_2m_min") or [0])[i] or 0)),
            "temp_max": round(float((daily.get("temperature_2m_max") or [0])[i] or 0)),
            "wind_max_kmh": round(float((daily.get("wind_speed_10m_max") or [0])[i] or 0)),
            "wind_max_lv": kmh_to_beaufort(float((daily.get("wind_speed_10m_max") or [0])[i] or 0)),
            "gust_max_kmh": round(float((daily.get("wind_gusts_10m_max") or [0])[i] or 0)),
            "gust_max_lv": kmh_to_beaufort(float((daily.get("wind_gusts_10m_max") or [0])[i] or 0)),
            "day_gust_max_kmh": round(day_gust_max),
            "day_gust_max_lv": kmh_to_beaufort(day_gust_max),
            "snow_sum_cm": round(snow_24h, 2),
            "vis_min_km": round(vis_min_km, 1),
            "low_cloud_avg": round(low_cloud_avg),
            "prob": prob,
            "slots": slots,
        })

    cur = t_data.get("current") or {}
    return {
        "elevation_m": round(float(t_data.get("elevation") or 2189)),
        "current": {
            "temp": round(float(cur.get("temperature_2m") or 0)),
            "wind_kmh": round(float(cur.get("wind_speed_10m") or 0)),
            "wind_lv": kmh_to_beaufort(float(cur.get("wind_speed_10m") or 0)),
            "gust_kmh": round(float(cur.get("wind_gusts_10m") or 0)),
            "gust_lv": kmh_to_beaufort(float(cur.get("wind_gusts_10m") or 0)),
            "weather_code": cur.get("weather_code", 0),
        },
        "days": day_forecasts,
        "cities": {
            "cbs_base": c_data[0] if len(c_data) > 0 else {},
            "shenyang": c_data[1] if len(c_data) > 1 else {},
        },
    }


def fetch_official_notices():
    """Fetch latest official tourism dynamics & notices from changbaishan.gov.cn."""
    sources = [
        ("http://changbaishan.gov.cn/zbsly/lydt/", "长白山管委会 · 旅游动态"),
        ("http://changbaishan.gov.cn/zbsly/lyfw/lyts/", "长白山管委会 · 旅游贴士"),
    ]
    items = []
    seen_titles = set()

    for base_url, source_name in sources:
        try:
            html = http_get_text(base_url, timeout=10)
            # Extract list entries containing link + optional date
            pattern = re.compile(
                r"<li[^>]*>\s*<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>\s*(?:<span[^>]*>(\d{4}-\d{2}-\d{2})</span>)?",
                re.S,
            )
            for href, raw_title, date_str in pattern.findall(html):
                title = re.sub(r"<[^>]+>", "", raw_title)
                title = " ".join(title.split()).strip()
                if len(title) < 6 or title in seen_titles:
                    continue
                if href.startswith("./"):
                    full_url = base_url + href[2:]
                elif href.startswith("../../"):
                    full_url = "http://changbaishan.gov.cn/" + href[6:]
                elif href.startswith("../"):
                    full_url = "http://changbaishan.gov.cn/zbsly/" + href[3:]
                elif href.startswith("/"):
                    full_url = "http://changbaishan.gov.cn" + href
                else:
                    full_url = href

                # Extract date from URL if span missing
                if not date_str:
                    dm = re.search(r"t(\d{4})(\d{2})(\d{2})_", full_url)
                    if dm:
                        date_str = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"

                seen_titles.add(title)
                items.append({
                    "title": title,
                    "url": full_url,
                    "date": date_str or "",
                    "source": "长白山发布公众号" if "mp.weixin.qq.com" in full_url else source_name,
                    "is_wechat": "mp.weixin.qq.com" in full_url,
                })
                if len(items) >= 10:
                    break
        except Exception:
            continue

    items.sort(key=lambda x: x.get("date") or "0000-00-00", reverse=True)
    return items[:8]


def main():
    now_bj = datetime.now(BJ_TZ)
    prev = {}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                prev = json.load(f)
        except Exception:
            prev = {}

    nmc_stations, nmc_alerts = fetch_nmc_stations()
    try:
        tianchi = fetch_tianchi_and_cities()
    except Exception as exc:
        tianchi = prev.get("tianchi") or {"error": str(exc)[:120], "days": []}

    notices = fetch_official_notices()
    if not notices and prev.get("official_notices"):
        notices = prev["official_notices"]

    payload = {
        "updated_at_bj": now_bj.strftime("%Y-%m-%d %H:%M"),
        "updated_iso": now_bj.isoformat(),
        "nmc_alerts": nmc_alerts,
        "nmc_stations": nmc_stations,
        "tianchi": tianchi,
        "official_notices": notices,
        "official_channels": {
            "wechat_scenic_url": "https://weixin.qq.com/r/njqCmlvEHQZirR-592_M",
            "wechat_fabu_url": "https://weixin.qq.com/r/KHXu9jHE5GybrXWV9yA6",
            "wechat_fabu_profile": "https://mp.weixin.qq.com/mp/profile_ext?action=home&__biz=MjM5Nzc3ODY4Ng==#wechat_redirect",
            "wechat_article_jump": "https://mp.weixin.qq.com/s/mbj2K9y_p6Z2kiUjLml0yg",
            "gov_portal": "http://changbaishan.gov.cn/zbsly/lydt/",
            "hotline": "400-000-6789",
        },
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(
        f"Updated {OUT_PATH} at {payload['updated_at_bj']} | "
        f"alerts={len(nmc_alerts)} stations={len(nmc_stations)} "
        f"tianchi_days={len(tianchi.get('days', []))} notices={len(notices)}"
    )


if __name__ == "__main__":
    main()
