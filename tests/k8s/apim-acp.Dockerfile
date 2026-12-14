# LAB/CI: the GA control-plane image plus the PostgreSQL JDBC driver (the image ships none).
# Production images come from WSO2's subscription registry with the driver baked in by the platform team.
ARG BASE=wso2/wso2am-acp:4.7.0
FROM ${BASE}
ARG APIM_HOME
COPY --chmod=0644 postgresql.jar ${APIM_HOME}/repository/components/lib/postgresql.jar
