# 接入一个新站点

适配器只做一件事：把一个站点的列表页或 API 响应变成 `list[Job]`。下游的
diff、报告、prompt、邮件都不需要知道站点字段名。

## 40 行以内的 HTML adapter

下面这个例子抓取一个虚构的 HTML 列表页。保存为
`jobwatch/example_source.py`；真实地址请放进本地 config。

```python
import re
from typing import Any, Callable
from urllib.request import urlopen
from jobwatch.model import Job
from jobwatch.sources import FetchError, JobSource

CARD_RE = re.compile(
    r'<a class="job" href="(?P<url>[^"]+)" data-id="(?P<id>[^"]+)".*?'
    r"<h2>(?P<title>.*?)</h2>.*?"
    r'<span class="rate">(?P<low>\d+)-(?P<high>\d+)</span>.*?'
    r'<span class="applicants">(?P<applicants>\d+)</span>',
    re.S,
)
class ExampleSource(JobSource):
    name = "example"
    def __init__(self, url: str, opener: Callable[..., Any] = urlopen):
        self.url, self.opener = url, opener
    def to_job(self, record):
        return Job(
            id=str(record["id"]), title=record["title"],
            status=record["status"], rate_min=float(record["rate_min"]),
            rate_max=float(record["rate_max"]),
            applicants=int(record["applicants"]),
            devices=("PC",), tags=tuple(record["tags"]),
            url=record.get("url"), raw=dict(record),
        )
    def fetch_all(self):
        try:
            with self.opener(self.url, timeout=20) as response:
                page = response.read().decode("utf-8", "replace")
        except OSError as exc:
            raise FetchError(f"example source failed: {exc}") from None
        jobs = []
        for match in CARD_RE.finditer(page):
            raw = match.groupdict()
            raw.update(status="RUNNING", tags=["数据"])
            jobs.append(self.to_job(raw))
        return jobs
```

在启动脚本里 import 一次，让它完成注册：

```python
from jobwatch.cli import main
from jobwatch.example_source import ExampleSource
from jobwatch.sources import SOURCES

SOURCES[ExampleSource.name] = ExampleSource
raise SystemExit(main())
```

配置里传入构造参数：

```json
{
  "source": {
    "type": "example",
    "url": "https://example.com/jobs"
  }
}
```

## 必须遵守的三条约定

1. `id` 必须在站点内稳定且唯一。改名、改价不算新条目；换了 id 才算。
2. `fetch_all()` 必须返回完整快照。失败时抛 `FetchError`，不要返回半页数据。
3. 站点特有字段放进 `raw`。渲染层可以读 `job.raw["projectDisplayId"]`，但
   不要把它提升成 `Job` 的公共字段。

测试时给 adapter 注入一个返回本地字节的 `opener`，不要访问真实站点。
