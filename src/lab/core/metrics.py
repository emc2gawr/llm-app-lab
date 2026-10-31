"""W3-D2：Prometheus 文本格式的进程内指标注册表。

为什么手写而不是引入 `prometheus_client`：
1. 当前只需要 HTTP 计数、延迟直方图、并发 gauge 三类指标，约 100 行就能覆盖；
2. 少一个运行时依赖，面试时每个数字/标签都能讲清楚；
3. 输出格式严格遵循 Prometheus text exposition format，接真实 Prometheus 不用改。

常用 PromQL（`/metrics` 只负责暴露原始指标，QPS/分位/错误率在查询侧算）：
- QPS：`rate(llm_gateway_requests_total[1m])`
- P95 延迟：
  `histogram_quantile(0.95, sum by (le) (rate(llm_gateway_request_duration_seconds_bucket[5m])))`
- 5xx 错误率：
  `sum(rate(llm_gateway_requests_total{status=~"5.."}[5m])) / sum(rate(llm_gateway_requests_total[5m]))`
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

METRIC_PREFIX = "llm_gateway"

# Prometheus 官方推荐的 HTTP 延迟桶（秒），再补 30s 覆盖慢模型。
# 桶必须是递增的；每个观测值会同时落进所有大于等于它的桶，渲染时才是累计值。
DEFAULT_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)


def _escape_label(value: str) -> str:
    """Prometheus label value 的转义规则：反斜杠、双引号、换行。"""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels(**pairs: str) -> str:
    """按传入顺序渲染 `{k="v",...}`；调用方保证 key 名是合法标识符。"""
    if not pairs:
        return ""
    rendered = ",".join(f'{name}="{_escape_label(value)}"' for name, value in pairs.items())
    return "{" + rendered + "}"


def _format_float(value: float) -> str:
    """秒级浮点用 9 位小数足够；去掉末尾 0，避免 0.020000000 这种噪音。"""
    text = f"{value:.9f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _bucket_label(upper: float) -> str:
    """桶上界：0.005 / 1 / 30；整数不写成 1.0。"""
    return f"{upper:g}"


@dataclass
class _Histogram:
    """一个 label 组合对应的直方图状态。"""

    buckets: list[int] = field(default_factory=lambda: [0] * len(DEFAULT_BUCKETS))
    count: int = 0
    sum_s: float = 0.0


class MetricsRegistry:
    """线程安全的进程内指标注册表。

    FastAPI 的同步路由跑在线程池里，中间件也会被多个请求并发调用，
    因此所有读写都在 `threading.Lock` 下完成。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # (method, path, status) -> 请求数
        self._requests: dict[tuple[str, str, str], int] = {}
        # (method, path) -> 延迟直方图
        self._durations: dict[tuple[str, str], _Histogram] = {}
        self._in_flight = 0

    def request_started(self) -> None:
        """请求进入时 +1，用于观察当前并发。"""
        with self._lock:
            self._in_flight += 1

    def observe(self, method: str, path: str, status: str | int, duration_s: float) -> None:
        """记录一次已完成请求；单独暴露给单元测试，不影响 in_flight。"""
        with self._lock:
            self._observe_locked(method, path, str(status), duration_s)

    def finish_request(
        self, method: str, path: str, status: str | int, duration_s: float
    ) -> None:
        """请求结束：先归还并发名额，再记录计数与延迟。"""
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1
            self._observe_locked(method, path, str(status), duration_s)

    def _observe_locked(self, method: str, path: str, status: str, duration_s: float) -> None:
        request_key = (method, path, status)
        self._requests[request_key] = self._requests.get(request_key, 0) + 1

        duration_key = (method, path)
        histogram = self._durations.get(duration_key)
        if histogram is None:
            histogram = _Histogram()
            self._durations[duration_key] = histogram

        histogram.count += 1
        histogram.sum_s += duration_s
        # 每个观测值累加到所有上界 >= duration 的桶，保证渲染结果是累计值。
        for index, upper in enumerate(DEFAULT_BUCKETS):
            if duration_s <= upper:
                histogram.buckets[index] += 1

    def reset(self) -> None:
        """清空全部指标；主要给测试用。"""
        with self._lock:
            self._requests.clear()
            self._durations.clear()
            self._in_flight = 0

    def render(self) -> str:
        """渲染成 Prometheus text exposition format。"""
        with self._lock:
            requests = sorted(self._requests.items())
            # 复制一份快照，避免渲染期间被其它线程修改。
            durations = sorted(
                (
                    key,
                    _Histogram(list(hist.buckets), hist.count, hist.sum_s),
                )
                for key, hist in self._durations.items()
            )
            in_flight = self._in_flight

        lines: list[str] = [
            f"# HELP {METRIC_PREFIX}_requests_total Total HTTP requests handled by the gateway.",
            f"# TYPE {METRIC_PREFIX}_requests_total counter",
        ]
        for (method, path, status), count in requests:
            labels = _labels(method=method, path=path, status=status)
            lines.append(f"{METRIC_PREFIX}_requests_total{labels} {count}")

        lines.extend(
            [
                f"# HELP {METRIC_PREFIX}_request_duration_seconds "
                "HTTP request latency in seconds.",
                f"# TYPE {METRIC_PREFIX}_request_duration_seconds histogram",
            ]
        )
        for (method, path), histogram in durations:
            for upper, bucket_count in zip(DEFAULT_BUCKETS, histogram.buckets, strict=True):
                labels = _labels(
                    method=method,
                    path=path,
                    le=_bucket_label(upper),
                )
                lines.append(
                    f"{METRIC_PREFIX}_request_duration_seconds_bucket{labels} {bucket_count}"
                )
            labels = _labels(method=method, path=path, le="+Inf")
            lines.append(
                f"{METRIC_PREFIX}_request_duration_seconds_bucket{labels} {histogram.count}"
            )
            labels = _labels(method=method, path=path)
            lines.append(
                f"{METRIC_PREFIX}_request_duration_seconds_sum{labels} "
                f"{_format_float(histogram.sum_s)}"
            )
            lines.append(
                f"{METRIC_PREFIX}_request_duration_seconds_count{labels} {histogram.count}"
            )

        lines.extend(
            [
                f"# HELP {METRIC_PREFIX}_in_flight_requests "
                "HTTP requests currently being processed.",
                f"# TYPE {METRIC_PREFIX}_in_flight_requests gauge",
                f"{METRIC_PREFIX}_in_flight_requests {in_flight}",
            ]
        )
        return "\n".join(lines) + "\n"
