# jobwatch

A small, standard-library-only pipeline for watching job listings:

```text
collect (JobSource)  ->  score (Scorer)  ->  notify (Notifier)
   |                         |                      |
   + paged_json              + none                 + email
   + jsonfile                + openai               + stdout
   + your adapter
```

Each stage is an ABC with multiple implementations. One implementation in every
layer works without a real platform, API key, LLM, SMTP server, or network, so a
fresh clone can exercise the complete path in about 30 seconds.

The built-in adapters are worked examples, not the product boundary. The
downstream pipeline sees only the normalized `Job` model.

## 30-second demo

```bash
git clone <this-repo-url> jobwatch
cd jobwatch
python -m jobwatch --config examples/config.example.json --dry-run
```

That command reads ten fake listings from `examples/sample_listings.json`, ranks
them with the deterministic `none` scorer, and prints the recommendations plus
the notification text. It does **not** use the network, read an API key, or send
email. A successful run starts like this:

```text
SUMMARY added=10 gone=0 status=0 matched=4 total=10
MATCH D1002 Python 数据采集脚本 30-45/时 申请0 CODE Python,爬虫
MATCH D1005 重新开放：模型评测标注 40-55/时 申请5 MODEL 数据,模型
...
Subject: 招聘监控 高星招募 2 条
```

`--dry-run` still appends one line to `examples/.demo-data/run.log`; the folder
is ignored by Git. No snapshots or reports are written.

## Why this exists

**Competition is a first-class signal.** Most job watchers rank by pay or
recency. This one treats applicant count as a first-class ranking input: a
quiet 30–45/hr listing can beat a 60–90/hr listing with hundreds of applicants.
The `none` scorer and the report both use that ordering.

**Item-level diffs, not page diffs.** A snapshot is keyed by the source's stable
job id. A renamed project, repost, or status flip (`PAUSE` -> `RUNNING`) becomes
a structured event. Nothing has to guess which HTML node changed.

**An LLM decides what is worth an inbox.** New or reopened listings pass a cheap
rule filter, then the scorer rates each one against a written profile and
returns strict JSON. Only listings at or above the configured minimum enter the
email. When nothing qualifies, nothing is sent.

**Partial results are refused.** The paged JSON adapter reconciles every page
against the declared total and rejects duplicate IDs or a short result. A sharp
drop relative to the last snapshot also aborts before any artifact is written.

**Zero runtime dependencies.** The package uses only the Python standard
library: `urllib`, `json`, `email`, `smtplib`, `subprocess`, `tomllib`, and
friends. `pytest` is a development-only extra.

## The normalized model

Every adapter maps its own record shape into:

```python
@dataclass(frozen=True)
class Job:
    id: str
    title: str
    status: str = ""
    rate_min: float | None = None
    rate_max: float | None = None
    currency: str = ""
    applicants: int | None = None
    devices: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    url: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)
```

`raw` is the escape hatch. Site-specific rendering, such as a
`projectDisplayId` or `itemType`, reads from `job.raw`; it never leaks into the
pipeline's public model. Snapshots still serialize the original raw record, so
old snapshots can be replayed by passing each record through the active
`source.to_job()`.

## Stage 1: collect

`JobSource.fetch_all()` returns one complete, validated `list[Job]`.

- `PagedJsonSource(base_url)` wraps the paged API client and maps:

  | Paged JSON field | `Job` field |
  | --- | --- |
  | `recruitmentId` | `id` |
  | `recruitmentName` | `title` |
  | `recruitmentStatus` | `status` |
  | `hourlyRateMin` / `hourlyRateMax` | `rate_min` / `rate_max` |
  | `applicationCount` | `applicants` |
  | `workDevices` | `devices` |
  | `domains` | `tags` |
  | everything else | `raw` |

- `JsonFileSource(path)` reads a top-level JSON array, or
  `{"items": [...]}`, using normalized field names. Every original item is kept
  in `raw`.

The complete source URL is never built into the package. It is resolved from
`--base-url`, then `JOBWATCH_BASE_URL`, then local `config.json`; if all are
empty, or the value is not an absolute `http://` / `https://` URL, the run
exits `2` and logs the reason.

Adding a site is intentionally small. See
[docs/adapter.md](docs/adapter.md) for a complete HTML-list adapter in under 40
lines.

## Stage 2: score

`Scorer.score(candidates)` returns `{job_id: Score(stars, reason)}`.

- `OpenAIScorer` posts to any OpenAI-compatible `/chat/completions` endpoint
  with `urllib.request`. It defaults to `https://api.openai.com/v1`, model
  `gpt-4o-mini`, and `OPENAI_API_KEY`; `base_url`, `model`, and keys can also
  target DeepSeek, Ollama, LM Studio, or another compatible server.
- `NoneScorer` is the deterministic default: no network, API key, or model.
  Sort candidates by applicants ascending, then `rate_max` descending. For
  `n > 1`, the candidate at zero-based rank `r` gets:

  ```text
  stars = round(10 * (n - 1 - r) / (n - 1))
  ```

  A single candidate gets 10 stars. Missing applicant counts sort last;
  missing rates sort after known rates; ties break by title and id. The result
  is deterministic and needs no model.

Prompt and profile are externalized. `PromptScorer` builds one prompt from the
profile and all candidate jobs, calls the backend, and validates the response:

- take the first `[` through the last `]`;
- require a JSON array;
- require a string `id` (legacy `recruitmentId` is accepted when `id` is absent;
  conflicting values are rejected) and a non-duplicate id per item;
- require an integer 0–10 `stars` (`bool` is rejected);
- require every candidate id to be present;
- normalize and truncate `reason` to 40 characters;
- retry exactly once on malformed output; two failures abort with exit `2`.

Set `scoring.profile_path` to your own Markdown profile. If it is absent, a
generic built-in profile is used. A missing or empty profile file fails with a
clear error instead of silently falling back. A generic example is in
`examples/profile.example.md`.

## Stage 3: notify

`Notifier.send(items, run_at)` delivers scored candidates.

- `EmailNotifier` builds the existing HTML and plain-text email and sends it
  through Gmail SMTP. Credentials come from `JOBWATCH_SMTP_USER` /
  `JOBWATCH_SMTP_PASS`, or from the TOML file configured by
  `notify.email.credentials_path`, which needs an `[imap]` user/password
  section.
- `StdoutNotifier` prints the same subject and plain-text body. This is what the
  JSON demo uses.

`--dry-run` never calls a notifier. It prints the composed subject/body instead,
so a preview cannot send mail or consume the next run's `added` set. The email
has Chinese text and HTML parts; the daily digest also keeps its Chinese
subject, fields, and ordering.

The daily digest still sends at most once per local day and is skipped with
`--no-digest`. `--no-score` refreshes the report and skips scoring and all
notification.

## Configuration

The complete JSON shape used by the demo:

```json
{
  "keywords": ["数据", "标注", "Python"],
  "default_threshold": 25,
  "snapshot_retention": 30,
  "display_name": "招聘监控",
  "out": ".demo-data",
  "source": {
    "type": "jsonfile",
    "path": "sample_listings.json"
  },
  "scoring": {
    "type": "none",
    "profile_path": null,
    "min_stars": 7
  },
  "notify": {
    "channel": "stdout"
  },
  "digest": {
    "enabled": false,
    "min_rate": 50,
    "max_applicants": 100
  }
}
```

Relative `source.path`, `scoring.profile_path`,
`notify.email.credentials_path`, and `out` are resolved from the config file's
directory, not the current shell directory.

The top-level `display_name` controls the email subjects and the HTML report
title. It defaults to `招聘监控`; a site-specific local config can override it.

`scoring` accepts:

| Key | Default | Meaning |
| --- | --- | --- |
| `type` | `none` | `none` or `openai` |
| `profile_path` | `null` | custom Markdown profile, relative to config |
| `min_stars` | `7` | notification threshold |
| `base_url` | OpenAI default | OpenAI-compatible endpoint |
| `model` | `gpt-4o-mini` | chat-completions model |
| `timeout` | `60` | HTTP timeout in seconds |
| `retries` | `1` | parse retries after the first attempt |

An existing local config with no `scoring` section resolves to `type=none` and
`min_stars=7`, with no profile file. It scores with the deterministic rule
without a network call.

`source` supports `type=paged_json` with `base_url`, `type=jsonfile` with
`path`, or any registered adapter plus adapter-specific string keys passed to
its constructor.

## CLI

All previous flags remain:

```text
--config PATH      config file
--base-url URL     configured listing endpoint override
--threshold N      recommendation minimum rate
--dry-run          print notification text, send/write nothing except run.log
--fetch-only       fetch and print counts, compare/write nothing
--min-stars N      override scoring.min_stars
--no-score         skip scoring and notification
--no-digest        skip the daily digest
--force            continue after a sharp snapshot drop
--out DIR          output directory
--report PATH      HTML report path
```

New overrides:

```text
--source NAME      override source.type
--scorer NAME      override scoring.type
--notifier NAME    override notify.channel
```

Examples:

```bash
python -m jobwatch --fetch-only
python -m jobwatch --dry-run --min-stars 8
python -m jobwatch --source jsonfile --scorer none --notifier stdout
```

`--fetch-only` prints exactly:

```text
fetched=<count>
total_elements=<count>
pages=<count>
```

## Output

| Path | Contents |
| --- | --- |
| `data/snapshots/<timestamp>Z.json` | Raw, complete source records |
| `data/latest.csv` | Readable normalized columns |
| `data/changes/<timestamp>.json` | Added/gone/status changes |
| `data/state.json` | Last digest date |
| `data/run.log` | One credential-free line per run |
| `report.html` | Self-contained dark HTML report |

Snapshots are pruned to `snapshot_retention`. The newest snapshot is loaded
through the active source's `to_job()`; existing snapshots therefore remain
replayable after the refactor.

Change JSON keeps the historical shape:

```json
{
  "runAt": "2026-11-20T14:30:00Z",
  "added": [],
  "gone": [],
  "statusChanged": [
    {"id": "...", "name": "...", "from": "PAUSE", "to": "RUNNING"}
  ],
  "total": 224
}
```

## Safety and exit codes

If a fetch returns less than half of the previous snapshot's record count, all
artifact writes are refused. Use `--force` only after confirming the drop is
real. A failed page, a duplicate id, or an incomplete declared total aborts
instead of producing a partial snapshot.

- `0`: success, including no additions, no candidates, or no candidate above
  `min_stars`.
- `2`: config, fetch, snapshot, scoring, or write failure.
- `3`: sanity refusal or notification failure.

Every successful run starts with:

```text
SUMMARY added=<count> gone=<count> status=<count> matched=<count> total=<count>
```

Diagnostics go to stderr. Email/digest status lines also go to stderr, except
in `--dry-run`, where the composed text goes to stdout.

## Tests

The test suite is fully offline: no network, real LLM, or SMTP connection. Run:

```bash
python -m pytest -q -p no:cacheprovider
```

The suite covers source mapping and JSON replay, normalized model helpers,
URL validation, pagination/retry/partial-result rules, prompt/profile loading,
strict score parsing and retry, deterministic `none` scoring, fake OpenAI HTTP
responses, item diffs, recommendation ordering, Chinese email/digest
rendering, credential redaction, notifier registries, demo config, snapshot
retention, sanity refusal, and CLI flows.

## Schedule

The following PowerShell block registers one task with three local-time daily
triggers at 09:00, 15:00, and 21:00. Replace the two placeholder paths before
running it, and use the same Windows account that should own the task:

```powershell
$Repo = 'C:\path\to\jobwatch'
$python = 'C:\path\to\python.exe'
$action = New-ScheduledTaskAction `
  -Execute $python `
  -Argument '-m jobwatch' `
  -WorkingDirectory $Repo
$triggers = @('09:00', '15:00', '21:00') | ForEach-Object {
  New-ScheduledTaskTrigger -Daily -At $_
}
$principal = New-ScheduledTaskPrincipal `
  -UserId "$env:USERDOMAIN\$env:USERNAME" `
  -LogonType Interactive `
  -RunLevel Limited

Register-ScheduledTask `
  -TaskName 'Job Watch' `
  -Action $action `
  -Trigger $triggers `
  -Principal $principal `
  -Description 'Scheduled recruitment listing change monitor.' `
  -Force
```

Check the registered triggers with:

```powershell
(Get-ScheduledTask -TaskName 'Job Watch').Triggers |
  Select-Object StartBoundary
```

The task uses the current user's interactive session so it can reach the
network. If the machine is asleep or logged out at a scheduled time, that
trigger will not run; the next run compares against the latest available
snapshot.

## Prior art and scope

General-purpose watchers such as [changedetection.io](https://github.com/dgtlmoon/changedetection.io),
[urlwatch](https://github.com/thp/urlwatch), [Huginn](https://github.com/huginn/huginn),
and [n8n](https://github.com/n8n-io/n8n) are more capable at page watching and
automation. This project focuses narrowly on keyed item diffs, competition-aware
ranking, and model-gated notifications.

Known limits: one built-in paged JSON adapter and one real notifier (Gmail),
Windows-first scheduling, no web UI, and no published release. The
adapter and notifier registries are intentionally small and replaceable.
