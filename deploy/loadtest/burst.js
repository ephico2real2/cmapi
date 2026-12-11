// Read pressure and competing validator plans. dryRun creates no request or Git branch.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';

const busy = new Counter('validator_busy');
const users = Array.from({length: 20}, (_, i) => open('/users/requester-' + i).trim());
const readers = Array.from({length: 20}, (_, i) => open('/users/viewer-' + i).trim());
const base = 'http://cmapi-portal.cmapi.svc:8080/api/v1';
const duration = __ENV.DURATION || '2m';
const planRate = Number(__ENV.PLAN_RATE || 6);
export const options = {
    scenarios: {
        plans: {executor: 'constant-arrival-rate', rate: planRate, timeUnit: '1s',
                duration, preAllocatedVUs: Math.min(32, planRate * 5), maxVUs: planRate * 5, exec: 'plans'},
        pages: {executor: 'constant-arrival-rate', rate: 12, timeUnit: '1s', duration,
                preAllocatedVUs: 12, maxVUs: 12 * 5, exec: 'pages'},
    },
    systemTags: ['name', 'status', 'scenario'],
};
export function plans() {
    const n = exec.scenario.iterationInTest;
    const body = {namespace: 'lt-burst-' + n + '-dev', tier: 'large', justification: 'Load test on kind',
                  labels: {'cmapi.net/team': 'lt-burst'}, annotations: {'cmapi.net/team-dl': 'lt-burst@ephico2real.com'}};
    const res = http.post(base + '/clusters/KIND/namespaces?dryRun=true', JSON.stringify(body),
        {timeout: '10s', headers: {Authorization: 'Bearer ' + users[n % 20], 'Content-Type': 'application/json'}, tags: {name: 'plans'}});
    busy.add(res.status === 503 && res.body.includes('validator-busy') ? 1 : 0);
}
export function pages() {
    const n = exec.scenario.iterationInTest;
    http.get(base + '/quotas', {timeout: '10s', headers: {Authorization: 'Bearer ' + readers[n % 20]}, tags: {name: 'quotas'}});
}
