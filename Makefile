.PHONY: test lint build up down smoke demo mxip client bank stop
test:            ## unit + integration tests (needs Docker for Testcontainers)
	cd services/mxtl-ledger && mvn -B -ntp verify
	integration/mi-extensions/scripts/install-mi-provided-jars.sh
	cd integration/mi-extensions && mvn -B -ntp verify
	python3 -m unittest discover -s clients/orbit-pay -p 'test_*.py'
	python3 -m unittest discover -s banks/northgate -p 'test_*.py'
lint:            ## architecture + contract lint
	python3 tests/arch/check_mi_boundaries.py integration/mi/src/main/wso2mi/artifacts
	python3 tests/arch/check_mi_timeout_sweep.py
	npx --yes @stoplight/spectral-cli@6 lint apim/payments-api/Definitions/swagger.yaml apim/permit-fees-api/Definitions/swagger.yaml --ruleset .spectral.yaml
build:           ## CAR, extension jar, JDBC driver, images
	integration/mi-extensions/scripts/install-mi-provided-jars.sh
	cd integration/mi-extensions && mvn -B -ntp package -DskipTests
	cd integration/mi && mvn -B -ntp package
	mkdir -p integration/build/lib && mvn -B -ntp dependency:copy -Dartifact=org.postgresql:postgresql:42.7.8 -DoutputDirectory=integration/build/lib
	docker compose -f deploy/compose/docker-compose.yml build
up:
	docker compose -f deploy/compose/docker-compose.yml up -d
down:
	docker compose -f deploy/compose/docker-compose.yml down -v
smoke:
	k6 run tests/k6/payments-smoke.js -e BASE_URL=https://localhost:8243/payments/v1 -e TOKEN=$$TOKEN -e INSECURE=1
demo:            ## demo console for non-technical demos (lab only; start the stack with scripts/e2e/run.sh first)
	python3 tools/demo-console/server.py
mxip: build      ## layer 2, the middleware: https://localhost:8243 (needs JDK 21, Maven, apictl, jq, PyYAML)
	scripts/e2e/run.sh
client:          ## layer 1, Orbit Pay's client app: http://localhost:8096 (after make mxip)
	scripts/e2e/orbit-pay.sh
bank:            ## layer 3, Northgate Bank: http://localhost:8097 for its staff, https://localhost:8447 for MXIP (after make mxip)
	scripts/e2e/northgate.sh
stop:            ## stop all three layers and delete their lab data
	docker compose -p orbit-pay down -v --remove-orphans
	docker compose -p northgate-bank down -v --remove-orphans
	docker compose -f deploy/compose/docker-compose.yml --profile dr down -v --remove-orphans
	rm -rf deploy/compose/.e2e/orbit-pay deploy/compose/.e2e/northgate
