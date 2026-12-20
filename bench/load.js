import { check } from 'k6';
import execution from 'k6/execution';
import http from 'k6/http';
import { Trend } from 'k6/metrics';

const base = __ENV.BASE_URL;
const vus = Number(__ENV.TEST_VUS || 20);
const iterations = Number(__ENV.TEST_ITERATIONS || 600);
const createTime = new Trend('create_ms', true);
const detailTime = new Trend('detail_ms', true);
const listTime = new Trend('list_ms', true);

export const options = {
  scenarios: { workflow: { executor: 'shared-iterations', vus, iterations, maxDuration: '90s' } },
  summaryTrendStats: ['med', 'p(95)', 'count'],
  thresholds: { checks: ['rate==1'], http_req_failed: ['rate==0'], dropped_iterations: ['count==0'] },
};

export default function () {
  const suffix = execution.scenario.iterationInTest.toString(16).padStart(12, '0');
  const key = __ENV.RUN_ID + '-0000-4000-8000-' + suffix;
  const saved = http.post(base + '/api/tickets', JSON.stringify({
    title: 'Load fixture ' + key, sla_seconds: 86400,
  }), { headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key } });
  createTime.add(saved.timings.duration);
  if (!check(saved, { 'created ticket': (r) => r.status === 201 })) return;

  const id = saved.json('id');
  const detail = http.get(base + '/api/tickets/' + id, { tags: { name: '/api/tickets/:id' } });
  detailTime.add(detail.timings.duration);
  check(detail, { 'retrieved same ticket': (r) => r.status === 200 && r.json('id') === id });

  const queue = http.get(base + '/api/tickets?status=open');
  listTime.add(queue.timings.duration);
  check(queue, { 'listed queue': (r) => r.status === 200 && Array.isArray(r.json('items')) });
}

export function handleSummary(data) {
  const values = data.metrics;
  return { stdout: JSON.stringify({
    vus, requested_iterations: iterations,
    iterations: values.iterations.values.count,
    requests: values.http_reqs.values.count,
    requests_per_second: values.http_reqs.values.rate,
    error_rate: values.http_req_failed.values.rate,
    p95_ms: {
      combined: values.http_req_duration.values['p(95)'],
      create: values.create_ms.values['p(95)'],
      detail: values.detail_ms.values['p(95)'],
      queue: values.list_ms.values['p(95)'],
    },
  }) + '\n' };
}