# Running the service

The service is the same classifier behind an HTTP API and a review page, with PostgreSQL, background workers and single sign-on.

```
sign-in provider --token--> client --> API --> PostgreSQL <-- workers --> Amazon Bedrock
                                        |     (jobs, queue, audit log)
                                   Prometheus
```

## Try the demo

This needs Docker, and Python for one command. A stand-in replaces Amazon Bedrock and replays answers recorded from Gemma 4 E4B for the 100 sample reviews. Any other review gets "No Issue". **The demo shows the workflow, not Nova's quality.**

```bash
docker build -t review-defects:local .
python deploy/make_env.py
docker compose -f deploy/compose.yaml -f deploy/compose.demo.yaml up -d --wait
docker compose -f deploy/compose.yaml -f deploy/compose.demo.yaml exec stubs python /dev-tools/demo.py
```

`make_env.py` writes random database passwords to `deploy/.env`, which Git ignores. The review page is at http://127.0.0.1:18080: sign in as **raj**. The API's own documentation is at http://127.0.0.1:18080/docs. To remove the demo and its data, run the same `docker compose` command with `down -v`.

If the build fails with `CERTIFICATE_VERIFY_FAILED`, antivirus or a company proxy is inspecting HTTPS. Add `--secret id=ca_bundle,src=FILE` to `docker build`, where `FILE` holds its root certificate. If a page hangs, reload it: Docker's port forwarding stalled 1–2% of responses on the Windows PC used for testing.

## Run it for real

1. Build with `--build-arg GIT_COMMIT=$(git rev-parse HEAD)`, so results record the code version.
2. Register an API with your sign-in provider, and a single-page app with the redirect address `https://YOUR-HOST/review/`. The provider must allow the page to call its token address from the browser (CORS). Assign the four roles below, and set the values below in `deploy/.env` or your platform's secret store.
3. Give the workers an AWS role with [the Bedrock policy](../infra/bedrock-policy.json). Leave `AWS_BEARER_TOKEN_BEDROCK` unset, not empty.
4. Run `python -m service.setup_db` as the database owner at each release. Then start the API and workers, which use a restricted account.
5. Put a TLS proxy in front of port 8000. Keep port 9100 (metrics) on a private network, because it has no sign-in.

| Setting | Used by | Meaning |
|---|---|---|
| `DATABASE_URL` | all | `postgresql+psycopg://user:password@host/database` |
| `APP_DB_USER`, `APP_DB_PASSWORD` | setup | The restricted account to create |
| `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL` | API | From your sign-in provider. Must use https |
| `OIDC_ROLES_CLAIM` | API | Token field that lists roles (default `roles`) |
| `OIDC_CLIENT_ID`, `OIDC_AUTHORIZE_URL`, `OIDC_TOKEN_URL` | API | For the review page. Leave the client ID unset to run the API alone |
| `OIDC_SCOPES` | API | Scopes the page asks for (default `openid`). Must yield an access token for `OIDC_AUDIENCE` |
| `BEDROCK_MODEL_ID`, `AWS_REGION` | worker | Model and region |
| `RETENTION_DAYS` | worker | Erase finished jobs after this many days (Compose: 90; otherwise off) |
| `MAX_ATTEMPTS` | worker | Tries per review before falling back to the rules (default 12, about 3 hours) |

`ALLOW_INSECURE_OIDC` and `ENABLE_DOCS` are for the demo.

## Review page

Reviewers sign in, see safety cases first, and confirm or correct each label. If two people open the same case, the first decision wins and the second person is told. The page has no access of its own: it calls the API with the reviewer's token, which is kept in memory, so reloading means signing in again.

## API

| Route | Role | Purpose |
|---|---|---|
| `POST /v1/jobs` | submitter | Send up to 1,000 reviews. Send an `Idempotency-Key` header to make retries safe |
| `GET /v1/jobs/{id}` | submitter, reviewer, auditor | Progress, versions used and current errors |
| `GET /v1/jobs/{id}/results` | submitter, reviewer, auditor | Results, with human decisions merged in |
| `GET /v1/queue`, `GET /v1/queue/{id}` | reviewer | Results waiting for a person |
| `POST /v1/queue/{id}/decision` | reviewer | Confirm or override |
| `GET /v1/me` | any | Who you are and your roles |
| `GET /v1/audit/verify` | auditor | Check the audit log |
| `POST /v1/erasures` | admin | Erase one review everywhere in the database |
| `GET /healthz`, `GET /readyz` | none | Health checks |

Submitters only see their own jobs. A person can hold several roles.

## When things fail

- **Bedrock is throttled or down:** reviews wait and are retried, for about three hours. After that the rules answer, and a person must check.
- **A worker dies:** its review is picked up again within 15 minutes. Finished reviews are never repeated.
- **The database restarts:** workers and the API reconnect.

[alerts.yml](alerts.yml) has Prometheus alerts for these cases, for review backlogs, and for errors found in the random sample. The rules have not been loaded into a live Prometheus, and the thresholds need agreeing.

## Not done yet

- **Never run on AWS, with a real sign-in provider or with Nova.** It has been tested on one machine with stand-ins.
- No rate limits per user, backups, high availability or load test. The image is scanned for known vulnerabilities, but nobody has worked through the findings.
- No database migrations. A release that changes tables will need them.
- Erasure does not reach database backups, or results that someone already downloaded.
- The review page has no automated browser tests, and has not had an accessibility review.
- Any reviewer can decide any item, including from a job they sent.
