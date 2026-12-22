// One API pod's share of the design load (#1126, decision 58): a third of it, since prod runs 3 pods.
// Four page routes share 3.33 arrivals/second and each sees 500 measured calls; suggestions are 6.67/second, 4000 calls.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';

const tokens = Array.from({length: 20}, (_, i) => open('/users/viewer-' + i).trim());
const invalid = new Counter('invalid_body');
const overloaded = new Counter('overloaded');
const retryAfter = new Counter('retry_after_on_503');
const base = 'http://cmapi-portal.cmapi.svc:8080/api/v1';
const routes = ['quotas', 'requests', 'expirations', 'namespaces', 'suggest'];
const scenarios = {};
const vuSeconds = 5;
// The page routes start 300 ms apart, so that one pod does not get all four at the same instant (#1126, decision 59).
const offsetMs = {quotas: 0, requests: 300, expirations: 600, namespaces: 900, suggest: 0};
for (const route of routes) {
    const rate = route === 'suggest' ? 40 : 5;
    for (const [phase, startMs, duration] of [['warmup', 0, '2m'], ['measure', 120000, '10m']]) {
        scenarios[route + '_' + phase] = {
            executor: 'constant-arrival-rate', startTime: (startMs + offsetMs[route]) + 'ms', duration, rate,
            timeUnit: '6s', preAllocatedVUs: route === 'suggest' ? 12 : 3, maxVUs: Math.ceil(rate / 6 * vuSeconds),
            exec: 'read', tags: {phase, route},
        };
    }
}
if (__ENV.DURATION === 'ramp') {
    for (const key of Object.keys(scenarios)) delete scenarios[key];
    // Multiples of one pod's share. checks.py reports them under the same numbers (RAMP_SHARES).
    for (const [step, multiple] of [0.25, 0.5, 1, 2, 4].entries()) {
        for (const route of routes) {
            const rate = (route === 'suggest' ? 160 : 20) * multiple;
            const maxVUs = Math.ceil(rate / 24 * vuSeconds);
            scenarios[route + '_step' + step] = {
                executor: 'ramping-arrival-rate', startTime: (3 * step) + 'm', timeUnit: '24s',
                startRate: rate,
                stages: [{duration: '3m', target: rate}],
                preAllocatedVUs: Math.min(4, maxVUs), maxVUs, exec: 'read', tags: {route, phase: 'ramp'},
            };
        }
    }
}
export const options = {scenarios, systemTags: ['status', 'name', 'scenario', 'expected_response']};

let cursor = '';
let page = 0;
export function read() {
    const route = exec.scenario.name.split('_')[0];
    const n = exec.scenario.iterationInTest;
    let path;
    if (route === 'quotas') {
        const variants = ['sort=name', 'sort=used', 'sort=severity', 'startsWith=a', 'q=pay', 'state=near-limit'];
        path = cursor ? '/quotas?sort=name&cursor=' + encodeURIComponent(cursor) : '/quotas?' + variants[n % 6];
    } else if (route === 'suggest') {
        path = '/quotas:suggest?q=' + ['pa', 'led', 'ord', 'team'][n % 4];
    } else if (route === 'namespaces') {
        path = '/clusters/SEED/namespaces?limit=50';
    } else {
        path = '/' + route + (route === 'requests' && n % 2 ? '?approver=me' : '');
    }
    const res = http.get(base + path, {timeout: '10s', headers: {Authorization: 'Bearer ' + tokens[n % 20]}, tags: {name: route}});
    let valid = false;
    if (res.status === 200) {
        let body;
        try { body = res.json(); } catch (_) { body = {}; }
        valid = body !== null && Array.isArray(body.items);
        if (valid && route === 'suggest') valid = body.items.length <= 10;
        else if (valid && route === 'namespaces') {
            valid = body.total === 5000 && body.clusterId === 'SEED' && body.items.length === 50;
        } else if (valid) {
            valid = body.page && body.page.total >= body.items.length && body.items.length <= 50;
        }
        if (valid && route === 'quotas' && (cursor || n % 6 === 0)) {
            page++;
            cursor = page < 5 && body.page ? body.page.nextCursor || '' : '';
            if (!cursor) page = 0;
        }
    }
    invalid.add(res.status === 200 && !valid ? 1 : 0);
    overloaded.add(res.status === 503 && res.body.includes('overloaded') ? 1 : 0);
    if (res.status === 503) retryAfter.add(res.headers['Retry-After'] ? 1 : 0);
}
