#!/usr/bin/env python3
"""
自然言語 → Claude API → intervals.icu 予定ワークアウト登録（既存予定は上書きしない）
intervals.icu に登録されたワークアウトは、intervals.icu ⇔ Zwift 連携で Zwift に自動反映される。

環境変数:
  ANTHROPIC_API_KEY      必須
  INTERVALS_API_KEY      必須（intervals.icu > Settings > Developer Settings）
  INTERVALS_ATHLETE_ID   必須（例: i123456）
  WORKOUT_REQUEST        必須。自然言語の依頼文
  RUN_KEY                任意。重複登録防止キー（Issue番号など）。既定: GITHUB_RUN_ID
  ON_CONFLICT            任意。同日に既存ワークアウトがある時: add(既定・併存) / skip / next_free
  WORKOUT_TYPE           任意。既定 VirtualRide
  DRY_RUN                任意。"true" なら登録せず内容だけ出力
  CLAUDE_MODEL           任意。既定 claude-sonnet-5-5
  RESULT_FILE            任意。結果Markdownの出力先。既定 result.md
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

import requests

JST = ZoneInfo("Asia/Tokyo")
BASE = "https://intervals.icu/api/v1"
WEEKDAYS_JA = "月火水木金土日"
EXT_PREFIX = "nlw-"  # この仕組みで作ったイベントの external_id 接頭辞

SYSTEM_PROMPT = """あなたは乗鞍ヒルクライムを目指すロードレーサーのコーチ兼、intervals.icu ワークアウト作成係です。
ユーザーの自然言語の依頼を、intervals.icu のワークアウトテキスト形式に変換し、必ず create_workouts ツールで返してください。

# intervals.icu ワークアウト記法（厳守）
- 各ステップは "- " で始める。時間は 30s / 5m / 1h5m、強度は %FTP（例: 88-93%）。
- ランプ: "- 10m ramp 50%-75%"
- ケイデンス指定: "- 5m 95% 100rpm"
- 繰り返し: セクション見出しの末尾に回数（例: "Main Set 4x"）を書き、その直下にステップを並べる。繰り返しブロックの前後は空行で区切る。
- 見出し例: Warmup / Main Set 3x / Recovery / Cooldown
- パワーは必ず %FTP で書く（Zwift側のFTPで解釈されるため W 指定は使わない）。

例:
Warmup
- 10m ramp 50%-75%

Openers 3x
- 1m 105%
- 1m 55%

Main Set 3x
- 15m 88-93% 85rpm
- 5m 55%

Cooldown
- 10m ramp 65%-45%

# ルール
- 日付は「今日」を基準に解決し YYYY-MM-DD で返す。曜日指定は次に来るその曜日（今日と同じ曜日なら今日）。
- 既存予定の一覧が与えられる。既存予定を変更・削除する提案はしない（この仕組みは追加しかできない）。
  依頼に日付指定がない場合は、既存ワークアウトのない日を優先して選ぶ。
- name は Zwift で見やすい短い英数字+日本語可（40文字以内）。
- notes には狙い・意識ポイントを日本語で1〜3行。
- message にはユーザー向けの短い説明（何をどの日に入れたか、注意点）を日本語で。
"""

TOOL = {
    "name": "create_workouts",
    "description": "intervals.icu に登録するワークアウトのリスト",
    "input_schema": {
        "type": "object",
        "properties": {
            "workouts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "YYYY-MM-DD"},
                        "name": {"type": "string"},
                        "notes": {"type": "string"},
                        "steps": {"type": "string", "description": "intervals.icu ワークアウト記法の本文"},
                    },
                    "required": ["date", "name", "steps"],
                },
            },
            "message": {"type": "string"},
        },
        "required": ["workouts", "message"],
    },
}


# ---------------- intervals.icu ----------------
class Intervals:
    def __init__(self, api_key: str, athlete_id: str):
        self.s = requests.Session()
        self.s.auth = ("API_KEY", api_key)
        self.aid = athlete_id

    def events(self, oldest: dt.date, newest: dt.date) -> list[dict]:
        r = self.s.get(
            f"{BASE}/athlete/{self.aid}/events",
            params={"oldest": oldest.isoformat(), "newest": newest.isoformat()},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()

    def create(self, events: list[dict]) -> list[dict]:
        # upsert を付けない = 常に新規作成。既存イベントは一切更新されない
        r = self.s.post(f"{BASE}/athlete/{self.aid}/events/bulk", json=events, timeout=30)
        if r.status_code >= 400:
            raise RuntimeError(f"intervals.icu {r.status_code}: {r.text[:500]}")
        return r.json()


# ---------------- Claude ----------------
def ask_claude(request_text: str, today: dt.date, existing: list[dict]) -> dict:
    import anthropic

    ex_lines = []
    for e in existing:
        if e.get("category") not in ("WORKOUT", "RACE_A", "RACE_B", "RACE_C", "NOTE"):
            continue
        d = (e.get("start_date_local") or "")[:10]
        mins = round((e.get("moving_time") or 0) / 60)
        load = e.get("icu_training_load") or e.get("load_target") or ""
        ex_lines.append(f"- {d} [{e.get('category')}] {e.get('name','')} {mins}min load:{load}")
    existing_txt = "\n".join(ex_lines) or "（なし）"

    user = (
        f"今日: {today.isoformat()}（{WEEKDAYS_JA[today.weekday()]}曜日・JST）\n\n"
        f"既存の予定（今後28日）:\n{existing_txt}\n\n"
        f"依頼:\n{request_text}"
    )
    client = anthropic.Anthropic()
    msg = client.messages.create(
        model=os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5"),
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": "create_workouts"},
        messages=[{"role": "user", "content": user}],
    )
    for block in msg.content:
        if block.type == "tool_use":
            return block.input
    raise RuntimeError("Claude がワークアウトを返しませんでした")


# ---------------- 検証・配置 ----------------
STEP_RE = re.compile(r"^-\s+\S")


def validate(w: dict, today: dt.date) -> str | None:
    try:
        d = dt.date.fromisoformat(w["date"])
    except Exception:
        return f"日付が不正: {w.get('date')}"
    if d < today:
        return f"過去の日付: {d}"
    if d > today + dt.timedelta(days=180):
        return f"日付が遠すぎる: {d}"
    if not any(STEP_RE.match(l.strip()) for l in w["steps"].splitlines()):
        return "ステップ行（'- 'で始まる行）がありません"
    return None


def resolve_date(d: dt.date, busy: set[dt.date], policy: str) -> dt.date | None:
    if d not in busy or policy == "add":
        return d
    if policy == "skip":
        return None
    for i in range(1, 15):  # next_free
        c = d + dt.timedelta(days=i)
        if c not in busy:
            return c
    return None


def main() -> int:
    req_text = os.environ.get("WORKOUT_REQUEST", "").strip()
    if not req_text:
        print("WORKOUT_REQUEST が空です", file=sys.stderr)
        return 1
    policy = os.environ.get("ON_CONFLICT", "add").lower()
    wtype = os.environ.get("WORKOUT_TYPE", "VirtualRide")
    dry = os.environ.get("DRY_RUN", "").lower() == "true"
    run_key = os.environ.get("RUN_KEY") or os.environ.get("GITHUB_RUN_ID") or dt.datetime.now().strftime("%Y%m%d%H%M%S")
    result_file = os.environ.get("RESULT_FILE", "result.md")

    icu = Intervals(os.environ["INTERVALS_API_KEY"], os.environ["INTERVALS_ATHLETE_ID"])
    today = dt.datetime.now(JST).date()
    existing = icu.events(today, today + dt.timedelta(days=28 + 180))
    near = [e for e in existing if (e.get("start_date_local") or "")[:10] <= (today + dt.timedelta(days=28)).isoformat()]

    plan = ask_claude(req_text, today, near)

    busy = {dt.date.fromisoformat(e["start_date_local"][:10]) for e in existing if e.get("category") == "WORKOUT"}
    used_ext = {e.get("external_id") for e in existing if e.get("external_id")}

    to_create, report, skipped = [], [], []
    for i, w in enumerate(plan.get("workouts", [])):
        err = validate(w, today)
        if err:
            skipped.append(f"{w.get('name','?')}: {err}")
            continue
        orig = dt.date.fromisoformat(w["date"])
        d = resolve_date(orig, busy, policy)
        if d is None:
            skipped.append(f"{w['name']}（{orig}）: 既存ワークアウトがあるためスキップ")
            continue
        ext = f"{EXT_PREFIX}{run_key}-{i}"
        if ext in used_ext:
            skipped.append(f"{w['name']}: 登録済み（同じ依頼の再実行）")
            continue
        desc = (w.get("notes", "").strip() + "\n\n" + w["steps"].strip()).strip()
        to_create.append({
            "category": "WORKOUT",
            "type": wtype,
            "start_date_local": f"{d.isoformat()}T00:00:00",
            "name": w["name"][:60],
            "description": desc,
            "external_id": ext,
        })
        if policy == "next_free":
            busy.add(d)
        moved = f"（{orig}から移動）" if d != orig else ""
        coexist = "・既存予定と併存" if (orig in busy and policy == "add") else ""
        report.append((d, w["name"], moved + coexist, desc))

    created = []
    if to_create and not dry:
        created = icu.create(to_create)

    # ---- 結果 ----
    lines = ["## " + ("🧪 DRY RUN（未登録）" if dry else f"✅ {len(created)}件を intervals.icu に登録しました")]
    lines.append("")
    lines.append(plan.get("message", ""))
    for d, name, note, desc in report:
        lines += ["", f"### {d}（{WEEKDAYS_JA[d.weekday()]}） {name} {note}", "```", desc, "```"]
    if skipped:
        lines += ["", "### スキップ"] + [f"- {s}" for s in skipped]
    lines += ["", "既存の予定は変更していません。Zwift には当日〜翌日分が「Workouts → Custom → Intervals.icu」に表示されます。",
              "", "https://intervals.icu/calendar"]
    out = "\n".join(lines)
    with open(result_file, "w", encoding="utf-8") as f:
        f.write(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
