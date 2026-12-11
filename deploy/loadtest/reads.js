// Four independent page routes share 10 arrivals/second. Each sees 1500 measured calls.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';

const tokens = Array.from({length: 20}, (_, i) => open('/users/viewer-' + i).trim());
const invalid = new Counter('invalid_body');
const base = 'http://cmapi-portal.cmapi.svc:8080/api/v1';
const routes = ['quotas', 'requests', 'expirations', 'namespaces', 'suggest'];
const scenarios = {};
const vuSeconds = 5;
for (const route of routes) {
    const rate = route === 'suggest' ? 40 : 5;
    for (const [phase, startTime, duration] of [['warmup', '0s', '2m'], ['measure', '2m', '10m']]) {
        scenarios[route + '_' + phase] = {
            executor: 'constant-arrival-rate', startTime, duration, rate,
            timeUnit: '2s', preAllocatedVUs: route === 'suggest' ? 12 : 3, maxVUs: Math.ceil(rate / 2 * vuSeconds),
            exec: 'read', tags: {phase, route},
        };
    }
}
if (__ENV.DURATION === 'ramp') {
    for (const key of Object.keys(scenarios)) delete scenarios[key];
    for (const [step, multiple] of [0.25, 0.5, 1, 2, 4].entries()) {
        for (const route of routes) {
            const rate = (route === 'suggest' ? 160 : 20) * multiple;
            scenarios[route + '_step' + step] = {
                executor: 'ramping-arrival-rate', startTime: (3 * step) + 'm', timeUnit: '8s',
                startRate: rate,
                stages: [{duration: '3m', target: rate}],
                preAllocatedVUs: 4, maxVUs: Math.ceil(rate / 8 * vuSeconds), exec: 'read', tags: {route, phase: 'ramp'},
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
}
