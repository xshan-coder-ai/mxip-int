.PHONY: test lint build up down smoke demo client
test:            ## unit + integration tests (needs Docker for Testcontainers)
	cd services/mxtl-ledger && mvn -B -ntp verify
	integration/mi-extensions/scripts/install-mi-provided-jars.sh
	cd integration/mi-extensions && mvn -B -ntp verify
	python3 -m unittest discover -s clients/orbit-pay -p 'test_*.py'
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
client:          ## Orbit Pay's client app next to the lab (start the stack with scripts/e2e/run.sh first)
	scripts/e2e/orbit-pay.sh
