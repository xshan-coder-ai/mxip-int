-- Dev roles mirroring production separation: owner runs migrations, app does DML only.
CREATE ROLE mxtl_app LOGIN PASSWORD 'dev-app-pw';
GRANT CONNECT ON DATABASE mxtl TO mxtl_app;
GRANT USAGE ON SCHEMA public TO mxtl_app;
CREATE DATABASE mi_coordination;
