import http from 'k6/http';
import { check, sleep } from 'k6';

// Load test for the highest-traffic authenticated read endpoints (issues #594, #1047).
// Run manually with:
//   k6 run -e BASE_URL=http://localhost:8080 \
//           -e ADMIN_USER=admin -e ADMIN_PASSWORD=admin \
//           infra/performance/k6/load-test.js
// Wired into .github/workflows/performance-test.yml as a scheduled (not per-PR) CI job.
// Login uses the English DTO fields (name/password). Thresholds follow CU74 SLOs.

const BASE_URL = __ENV.BASE_URL || 'http://localhost:8080';
const ADMIN_USER = __ENV.ADMIN_USER || 'admin';
const ADMIN_PASSWORD = __ENV.ADMIN_PASSWORD || 'admin';
// K6_PROFILE=smoke is a short single-user pass. The default load profile is the
// CU74 run (10 virtual users). Both profiles use the same thresholds.
const PROFILE = __ENV.K6_PROFILE || 'load';
const PROFILES = {
  smoke: {
    stages: [
      { duration: '15s', target: 1 },
      { duration: '30s', target: 1 },
      { duration: '15s', target: 0 },
    ],
  },
  load: {
    stages: [
      { duration: '30s', target: 10 },
      { duration: '1m', target: 10 },
      { duration: '30s', target: 0 },
    ],
  },
};
if (!PROFILES[PROFILE]) {
  throw new Error('K6_PROFILE must be smoke or load');
}

export const options = {
  stages: PROFILES[PROFILE].stages,
  thresholds: {
    // CU74 objective: p95 < 2s; absolute response budget under load is < 10s.
    http_req_duration: ['p(95)<2000'],
    http_req_failed: ['rate<0.01'],
  },
};

export function setup() {
  const loginRes = http.post(
      `${BASE_URL}/api/v1/users/login`,
      JSON.stringify({ name: ADMIN_USER, password: ADMIN_PASSWORD }),
      { headers: { 'Content-Type': 'application/json' } },
  );

  check(loginRes, {
    'login succeeded': (r) => r.status === 200 && r.json('token') !== undefined,
  });

  return { token: loginRes.json('token') };
}

export default function (data) {
  const params = {
    headers: { Authorization: `Bearer ${data.token}` },
  };

  const endpoints = [
    { name: 'managements', url: `${BASE_URL}/api/v1/managements` },
    { name: 'budgets', url: `${BASE_URL}/api/v1/budgets` },
    { name: 'procedures', url: `${BASE_URL}/api/v1/procedures` },
  ];

  for (const endpoint of endpoints) {
    const res = http.get(endpoint.url, params);
    check(res, {
      [`${endpoint.name}: status is 200`]: (r) => r.status === 200,
    });
  }

  sleep(1);
}

export function handleSummary(data) {
  return {
    'summary.json': JSON.stringify(data),
  };
}
