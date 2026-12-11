import { SharedArray } from 'k6/data';
import exec from 'k6/execution';
import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';

const workload = new SharedArray('taxi query fixtures', () =>
  JSON.parse(open(__ENV.BENCH_WORKLOAD)),
);
const rate = Number(__ENV.BENCH_RATE);
const warmup = Number(__ENV.BENCH_WARMUP);
const duration = Number(__ENV.BENCH_DURATION);
const timeout = Number(__ENV.BENCH_TIMEOUT);
const preAllocatedVUs = Number(__ENV.BENCH_VUS);
const endpoint = `${__ENV.BENCH_BASE_URL}/heatmap/${__ENV.BENCH_VARIANT}`;

function scenario(seconds) {
  return {
    executor: 'constant-arrival-rate',
    duration: `${seconds}s`,
    rate,
    timeUnit: '1s',
    preAllocatedVUs,
    gracefulStop: `${timeout + 1}s`,
  };
}

const scenarios = {};
if (warmup > 0) {
  scenarios.warmup = scenario(warmup);
}
scenarios.measure = {
  ...scenario(duration),
  startTime: `${warmup > 0 ? warmup + timeout + 1 : 0}s`,
};

export const options = {
  scenarios,
  maxRedirects: 0,
  systemTags: ['name', 'method', 'status', 'scenario', 'error', 'error_code', 'expected_response'],
  summaryTrendStats: ['count', 'avg', 'med', 'p(95)', 'max'],
  thresholds: { 'dropped_iterations{scenario:measure}': ['count>=0'] },
};

const attempts = new Counter('bench_attempts');
const successes = new Counter('bench_successes');
const latency = new Trend('bench_latency_ms', true);
const latencyByWindow = {
  1: new Trend('bench_latency_1h_ms', true),
  24: new Trend('bench_latency_24h_ms', true),
};
const sqlCount = new Trend('bench_sql_count');
const sqlTime = new Trend('bench_sql_ms', true);
const poolWait = new Trend('bench_pool_wait_ms', true);

function validPayload(response, zones) {
  if (response.status !== 200) {
    return false;
  }
  try {
    const counts = response.json('counts');
    return Array.isArray(counts) && counts.length === zones.length &&
      counts.every((row, index) =>
        row && row.zone_id === zones[index] &&
        Number.isInteger(row.count) && row.count >= 0,
      );
  } catch {
    return false;
  }
}

function recordHeader(response, name, trend) {
  const key = Object.keys(response.headers).find((header) => header.toLowerCase() === name);
  if (key !== undefined && response.headers[key].trim() !== '') {
    const value = Number(response.headers[key]);
    if (Number.isFinite(value) && value >= 0) {
      trend.add(value);
    }
  }
}

export default function () {
  const fixture = workload[exec.scenario.iterationInTest % workload.length];
  const measured = exec.scenario.name === 'measure';
  const url = `${endpoint}?start=${encodeURIComponent(fixture.start)}&end=${encodeURIComponent(fixture.end)}&zones=${fixture.zones.join(',')}`;
  if (measured) {
    attempts.add(1);
  }
  const start = Date.now();
  const response = http.get(url, {
    timeout: `${timeout}s`,
    tags: { name: '/heatmap/:variant', window_hours: String(fixture.window_hours) },
  });
  const elapsed = Date.now() - start;
  if (measured && validPayload(response, fixture.zones)) {
    successes.add(1);
    latency.add(elapsed);
    latencyByWindow[fixture.window_hours].add(elapsed);
    recordHeader(response, 'x-sql-count', sqlCount);
    recordHeader(response, 'x-sql-ms', sqlTime);
    recordHeader(response, 'x-pool-wait-ms', poolWait);
  }
}

export function handleSummary(data) {
  return { [__ENV.BENCH_SUMMARY]: JSON.stringify(data, null, 2) };
}
