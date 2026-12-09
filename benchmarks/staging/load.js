// API load on staging without the model (docs/testing/end-to-end.md, section 8), run by load.sh.
// A mix of what users do between documents: list and open cases, list workflows and approvals,
// create a case with a small PDF (no pipeline, so no GPU time). The arrival rate steps up
// so the report shows where latency or errors start to climb.
import http from "k6/http";
import { check } from "k6";

const API = __ENV.API_BASE;
const PDF = open("/work/load.pdf", "b");
const STAGE = Number(__ENV.STAGE_SECONDS || 120);

export const options = {
  scenarios: {
    mix: {
      executor: "ramping-arrival-rate",
      startRate: 5,
      timeUnit: "1s",
      preAllocatedVUs: 50,
      maxVUs: 300,
      stages: [5, 10, 20, 40, 80].map((rate) => ({ target: rate, duration: `${STAGE}s` })),
    },
  },
  // One threshold per request name, so the summary breaks latency down by endpoint.
  thresholds: Object.fromEntries([
    ["http_req_failed", ["rate<0.01"]],
    ["http_req_duration", ["p(95)<1000"]],
    ...["list cases", "get case", "list workflows", "list approvals", "create case", "token"].map(
      (name) => [`http_req_duration{name:${name}}`, ["p(95)<1000"]],
    ),
  ]),
  summaryTrendStats: ["med", "p(95)", "p(99)", "max"],
};

let token = "";
let tokenAt = 0;

function auth() {
  if (Date.now() - tokenAt > 120_000) {
    const response = http.post(
      __ENV.TOKEN_URL,
      {
        grant_type: "client_credentials",
        client_id: "repody-tester",
        client_secret: __ENV.SECRET,
      },
      { tags: { name: "token" } },
    );
    token = response.json("access_token");
    tokenAt = Date.now();
  }
  return { headers: { Authorization: `Bearer ${token}` } };
}

export default function () {
  const params = auth();
  const pick = Math.random();
  if (pick < 0.4) {
    const list = http.get(`${API}/cases?limit=25`, { ...params, tags: { name: "list cases" } });
    check(list, { "list 200": (r) => r.status === 200 });
    const items = list.status === 200 ? list.json("items") : [];
    if (items.length) {
      const id = items[Math.floor(Math.random() * items.length)].id;
      check(http.get(`${API}/cases/${id}`, { ...params, tags: { name: "get case" } }), {
        "case 200": (r) => r.status === 200,
      });
    }
  } else if (pick < 0.6) {
    check(http.get(`${API}/workflows?limit=50`, { ...params, tags: { name: "list workflows" } }), {
      "workflows 200": (r) => r.status === 200,
    });
  } else if (pick < 0.8) {
    check(http.get(`${API}/approvals?limit=25`, { ...params, tags: { name: "list approvals" } }), {
      "approvals 200": (r) => r.status === 200,
    });
  } else {
    const body = {
      case: JSON.stringify({ external_ref: `load-${__VU}-${__ITER}` }),
      files: http.file(PDF, "load.pdf", "application/pdf"),
    };
    check(
      http.post(`${API}/cases/with-files`, body, { ...params, tags: { name: "create case" } }),
      {
        "create 201": (r) => r.status === 201,
      },
    );
  }
}
