#!/bin/bash

# Notaire — Run SonarQube static analysis against the backend and the frontend.
#
# Handles SonarQube Community first-run flow automatically:
#   1. Waits for SonarQube to be UP.
#   2. Changes the default admin password (Sonar forces this on first login).
#   3. Generates an analysis token (idempotent).
#   4. Applies the "Notaire way" quality gate and the new-code period to both projects.
#   5. Analyzes notaire-backend (Maven, JaCoCo) and notaire-frontend (scanner container,
#      Vitest lcov, ESLint report), waiting for each quality gate; exits non-zero if one fails.
#
# Credentials come from the infra env file (see common.sh for the lookup order).
# The analysis targets the application checkout in $NOTAIRE_APP_ROOT.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$SCRIPT_DIR/common.sh"
ENV_FILE="$(resolve_env_file)"
if [ -z "${NOTAIRE_APP_ROOT:-}" ]; then
    echo "NOTAIRE_APP_ROOT is required to analyze an application checkout" >&2
    exit 2
fi
APP_DIR="$NOTAIRE_APP_ROOT"
cd "$APP_DIR"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; BLUE='\033[0;34m'; NC='\033[0m'

# shellcheck disable=SC1091
set -a; [ -f "$ENV_FILE" ] && . "$ENV_FILE"; set +a

SONAR_URL="http://localhost:9000"
SONAR_USER="${SONAR_ADMIN_USER:-admin}"
SONAR_DEFAULT_PASS="admin"
SONAR_NEW_PASS="${SONAR_ADMIN_PASSWORD:-admin}"
BACKEND_KEY="notaire-backend"
FRONTEND_KEY="notaire-frontend"
GATE_NAME="Notaire way"
SCANNER_IMAGE="sonarsource/sonar-scanner-cli:12.2.0.4256_8.1.0"
# Compose project name varies (notaire_ vs infra_); prefer an existing network.
if [ -n "${SONAR_DOCKER_NETWORK:-}" ]; then
    SONAR_NETWORK="$SONAR_DOCKER_NETWORK"
elif docker network inspect notaire_devsecops-network >/dev/null 2>&1; then
    SONAR_NETWORK="notaire_devsecops-network"
elif docker network inspect infra_devsecops-network >/dev/null 2>&1; then
    SONAR_NETWORK="infra_devsecops-network"
else
    SONAR_NETWORK="notaire_devsecops-network"
fi

echo -e "${BLUE}=== SonarQube analysis for Notaire (backend + frontend) ===${NC}\n"

# 1. Wait for SonarQube to report UP
echo -ne "${YELLOW}Waiting for SonarQube to be UP...${NC}"
for i in $(seq 1 80); do
    STATUS=$(curl -s -m 5 "$SONAR_URL/api/system/status" 2>/dev/null | sed -n 's/.*"status":"\([A-Z]*\)".*/\1/p')
    if [ "$STATUS" = "UP" ]; then echo -e " ${GREEN}UP${NC}"; break; fi
    echo -n "."; sleep 5
    if [ "$i" = "80" ]; then echo -e " ${RED}timeout${NC}"; exit 1; fi
done

# Helper: does a given password authenticate?
auth_works() {
    local pass="$1"
    local code
    code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -u "$SONAR_USER:$pass" "$SONAR_URL/api/authentication/validate" 2>/dev/null)
    [ "$code" = "200" ] && curl -s -m 5 -u "$SONAR_USER:$pass" "$SONAR_URL/api/authentication/validate" | grep -q '"valid":true'
}

# 2. Establish a working password
if auth_works "$SONAR_NEW_PASS"; then
    WORKING_PASS="$SONAR_NEW_PASS"
    echo -e "${GREEN}✓ Authenticated with configured password${NC}"
elif auth_works "$SONAR_DEFAULT_PASS"; then
    echo -e "${YELLOW}First login — changing default admin password...${NC}"
    curl -s -u "$SONAR_USER:$SONAR_DEFAULT_PASS" -X POST \
        "$SONAR_URL/api/users/change_password" \
        --data-urlencode "login=$SONAR_USER" \
        --data-urlencode "previousPassword=$SONAR_DEFAULT_PASS" \
        --data-urlencode "password=$SONAR_NEW_PASS" >/dev/null || true
    if auth_works "$SONAR_NEW_PASS"; then
        WORKING_PASS="$SONAR_NEW_PASS"
        echo -e "${GREEN}✓ Password updated${NC}"
    else
        WORKING_PASS="$SONAR_DEFAULT_PASS"
    fi
else
    echo -e "${RED}✗ Could not authenticate to SonarQube with configured or default password${NC}"
    exit 1
fi

# 3. Generate / reuse an analysis token.
# A persisted SONAR_TOKEN can go stale when the Sonar volume is recreated (#1862
# pipeline: HTTP 200 + valid:false → frontend scanner 401). Validate before reuse.
token_works() {
    local token="$1"
    [ -n "$token" ] || return 1
    curl -s -m 5 -u "$token:" "$SONAR_URL/api/authentication/validate" 2>/dev/null \
        | grep -q '"valid":true'
}

if [ -n "${SONAR_TOKEN:-}" ] && ! token_works "$SONAR_TOKEN"; then
    echo -e "${YELLOW}Stored SONAR_TOKEN is invalid — regenerating...${NC}"
    SONAR_TOKEN=""
fi

if [ -z "${SONAR_TOKEN:-}" ]; then
    echo -e "${YELLOW}Generating analysis token...${NC}"
    # Revoke any existing token with the same name, then (re)generate.
    curl -s -u "$SONAR_USER:$WORKING_PASS" -X POST \
        "$SONAR_URL/api/user_tokens/revoke" --data-urlencode "name=notaire-ci" >/dev/null 2>&1 || true
    SONAR_TOKEN=$(curl -s -u "$SONAR_USER:$WORKING_PASS" -X POST \
        "$SONAR_URL/api/user_tokens/generate" --data-urlencode "name=notaire-ci" \
        | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
    if [ -n "$SONAR_TOKEN" ]; then
        # Persist token back into .env for reuse
        if grep -q '^SONAR_TOKEN=' "$ENV_FILE" 2>/dev/null; then
            sed -i.bak "s|^SONAR_TOKEN=.*|SONAR_TOKEN=$SONAR_TOKEN|" "$ENV_FILE" && rm -f "$ENV_FILE.bak"
        else
            echo "SONAR_TOKEN=$SONAR_TOKEN" >> "$ENV_FILE"
        fi
        echo -e "${GREEN}✓ Token generated and saved to .env${NC}"
    fi
fi

if [ -z "$SONAR_TOKEN" ]; then
    echo -e "${RED}✗ Failed to obtain a Sonar token${NC}"
    exit 1
fi

# 4. Quality gate ("Notaire way" = copy of "Sonar way" with new-code coverage >= 70%
#    and new BLOCKER/CRITICAL/MAJOR = 0 — issue #1737) and new-code period
api() { curl -s -u "$SONAR_USER:$WORKING_PASS" -X POST "$SONAR_URL/api/$1" "${@:2}"; }

gate_json() {
    curl -s -u "$SONAR_USER:$WORKING_PASS" \
        "$SONAR_URL/api/qualitygates/show?name=$(echo "$GATE_NAME" | sed 's/ /%20/g')"
}

ensure_severity_conditions() {
    # Idempotent: create or update GT/0 conditions for new high-severity metrics (#1737).
    local json metric cond_id
    json=$(gate_json)
    for metric in new_blocker_violations new_critical_violations new_major_violations; do
        cond_id=$(printf '%s' "$json" | python3 -c "
import sys, json
data = json.load(sys.stdin)
print(next((str(c['id']) for c in data.get('conditions', []) if c.get('metric') == '$metric'), ''))
")
        if [ -n "$cond_id" ]; then
            api qualitygates/update_condition \
                --data-urlencode "id=$cond_id" \
                --data-urlencode "metric=$metric" \
                --data-urlencode "op=GT" \
                --data-urlencode "error=0" >/dev/null || true
        else
            api qualitygates/create_condition \
                --data-urlencode "gateName=$GATE_NAME" \
                --data-urlencode "metric=$metric" \
                --data-urlencode "op=GT" \
                --data-urlencode "error=0" >/dev/null || true
        fi
    done
}

if ! curl -s -u "$SONAR_USER:$WORKING_PASS" "$SONAR_URL/api/qualitygates/list" | grep -q "\"name\":\"$GATE_NAME\""; then
    api qualitygates/copy --data-urlencode "sourceName=Sonar way" --data-urlencode "name=$GATE_NAME" >/dev/null
    COVERAGE_ID=$(gate_json \
        | python3 -c "import sys,json;print(next((c['id'] for c in json.load(sys.stdin)['conditions'] if c['metric']=='new_coverage'),''))")
    [ -n "$COVERAGE_ID" ] && api qualitygates/update_condition --data-urlencode "id=$COVERAGE_ID" \
        --data-urlencode "metric=new_coverage" --data-urlencode "op=LT" --data-urlencode "error=70" >/dev/null
    echo -e "${GREEN}✓ Quality gate '$GATE_NAME' created${NC}"
fi
# Sonar way ships new_violations=0 (any severity). Notaire way (#1737) ratchets
# BLOCKER/CRITICAL/MAJOR only — drop the catch-all so MINOR/INFO noise does not
# fail the gate while the severity conditions still do.
NEW_VIOLATIONS_ID=$(gate_json | python3 -c "
import sys, json
print(next((str(c['id']) for c in json.load(sys.stdin).get('conditions', []) if c.get('metric') == 'new_violations'), ''))
")
if [ -n "$NEW_VIOLATIONS_ID" ]; then
    api qualitygates/delete_condition --data-urlencode "id=$NEW_VIOLATIONS_ID" >/dev/null || true
fi
ensure_severity_conditions
echo -e "${GREEN}✓ Quality gate '$GATE_NAME' ratchets new_blocker/critical/major (error=0)${NC}"
# Community Edition only honours the GLOBAL new-code definition; a project-level
# set returns 200 but leaves the inherited default. Prefer PREVIOUS_VERSION so the
# severity ratchet (#1737) measures changes since the last product version event,
# not an accidental whole-tree leak after a snapshot→semver bump (#1862 hygiene).
api new_code_periods/set --data-urlencode "type=PREVIOUS_VERSION" >/dev/null
echo -e "${GREEN}✓ Global new-code period set to PREVIOUS_VERSION${NC}"
PRODUCT_VERSION="$(mvn -q -DforceStdout -Dexpression=project.version help:evaluate 2>/dev/null || true)"
PRODUCT_VERSION="${SONAR_PROJECT_VERSION:-${PRODUCT_VERSION:-0.0.0}}"
for KEY in "$BACKEND_KEY" "$FRONTEND_KEY"; do
    api projects/create --data-urlencode "project=$KEY" --data-urlencode "name=$KEY" >/dev/null 2>&1 || true
    api qualitygates/select --data-urlencode "gateName=$GATE_NAME" --data-urlencode "projectKey=$KEY" >/dev/null
done

FAILED=0

# 5. Backend: tests + JaCoCo report, then the Maven scanner (settings live in backend-api/pom.xml).
# Force projectKey so the reactor root (notaire-root) does not steal the dashboard from
# the gate selected for notaire-backend (#1535 triage).
echo -e "${YELLOW}Backend: Maven build + Sonar analysis (this can take a few minutes)...${NC}"
mvn -B -pl backend-api -am clean test \
    org.jacoco:jacoco-maven-plugin:report \
    org.sonarsource.scanner.maven:sonar-maven-plugin:sonar \
    -Dsonar.host.url="$SONAR_URL" \
    -Dsonar.token="$SONAR_TOKEN" \
    -Dsonar.projectKey="$BACKEND_KEY" \
    -Dsonar.projectName="$BACKEND_KEY" \
    -Dsonar.projectVersion="$PRODUCT_VERSION" \
    -Dsonar.scm.provider=git \
    -Dsonar.qualitygate.wait=true || FAILED=1

# 6. Frontend: Vitest lcov + ESLint JSON report, then the scanner container on the Sonar network.
# Mount the monorepo (not only frontend/) so the scanner can see .git. Without SCM,
# Community "new code" covers the whole tree and the quality gate fails with dozens of
# legacy violations (#1680).
echo -e "${YELLOW}Frontend: Vitest coverage + ESLint report + Sonar analysis...${NC}"
(
    cd frontend
    npm run test:coverage --silent
    npx eslint src -f json -o coverage/eslint-report.json || true
)
# Give the JS/TS bridge enough heap; the default OOMs on this monorepo
# ("bridge server is unresponsive", #1862 hygiene re-run).
docker run --rm --network "$SONAR_NETWORK" \
    -v "$APP_DIR:/usr/src" \
    -w /usr/src/frontend \
    -e SONAR_HOST_URL="http://devsecops-sonarqube:9000" -e SONAR_TOKEN="$SONAR_TOKEN" \
    -e SONAR_SCANNER_JAVA_OPTS="${SONAR_SCANNER_JAVA_OPTS:--Xmx2g}" \
    "$SCANNER_IMAGE" \
    -Dsonar.projectBaseDir=/usr/src/frontend \
    -Dsonar.projectVersion="$PRODUCT_VERSION" \
    -Dsonar.scm.provider=git \
    -Dsonar.qualitygate.wait=true || FAILED=1

echo ""
if [ "$FAILED" = "0" ]; then
    echo -e "${GREEN}✓ Both analyses passed the '$GATE_NAME' quality gate.${NC}"
else
    echo -e "${RED}✗ An analysis failed or violated the quality gate.${NC}"
fi
echo -e "Backend:  ${YELLOW}$SONAR_URL/dashboard?id=$BACKEND_KEY${NC}"
echo -e "Frontend: ${YELLOW}$SONAR_URL/dashboard?id=$FRONTEND_KEY${NC}"
exit "$FAILED"
