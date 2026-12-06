# nl-workout

自然言語 → Claude API → intervals.icu → Zwift。既存の予定は上書きしません（新規追加のみ）。

## セットアップ（スマホのみ）
1. GitHubアプリ/ブラウザで新規リポジトリを作り、このフォルダの中身をアップロード
2. Settings → Secrets and variables → Actions に登録
   - `ANTHROPIC_API_KEY`
   - `INTERVALS_API_KEY`（intervals.icu → Settings → Developer Settings）
   - `INTERVALS_ATHLETE_ID`（例: `i123456`）
3. intervals.icu → Settings → Zwift で Connect し「Upload planned workouts」をON（Virtual Ride を対象に）
4. Zwift の FTP を intervals.icu と揃える（強度は %FTP で送るため）

## 使い方
Issueを作るだけ。タイトルを `wo:` で始める。

```
wo: 火曜にSST 3x15分、木曜は90分エンデュランス
```

- 本文に追記すれば依頼文の続きとして扱う。本文に `dry` の1行だけ書くと登録せず確認のみ
- 結果はIssueにコメントされ、自動でクローズ
- Actionsタブの「Run workflow」からも実行可（同日衝突時の動作・DRY RUNを選択可）

## 既存予定の扱い（ON_CONFLICT）
| 値 | 動作 |
|---|---|
| `add`（既定） | 同じ日に追加して併存。既存は変更しない |
| `next_free` | 既存ワークアウトのない次の日へずらす |
| `skip` | その日の分は登録しない |

既定を変えたい場合は Actions の Variables に `ON_CONFLICT` を設定。

- `upsert` を使わず常に新規作成するので、既存イベントは更新されません
- external_id `nlw-issue<番号>-<n>` で、同じIssueを再実行しても二重登録しません
- Zwift には当日〜翌日分が `Workouts → Custom → Intervals.icu` に表示されます
