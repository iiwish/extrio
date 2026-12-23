# Self-hosting behind Nginx

Use [SQLite Compose](../compose.yaml) for local evaluation. For a team deployment,
follow the [PostgreSQL profile](../compose.postgres.yaml) and
[operations guide](../docs/self-hosted-operations.md).

1. Supply a unique `EXTRIO_POSTGRES_PASSWORD` through your secret manager. Set
   `EXTRIO_CORS_ORIGINS=https://extrio.example.com` using your actual origin.
   Keep the API and web ports on loopback, authentication enabled and secure cookies on.
2. From the repository root, run `docker compose -f compose.postgres.yaml up --build --wait`.
3. Install [the Nginx example](nginx.example.conf) on the same host. Replace the
   hostname and certificate paths. Restrict HTTPS to administrators at the firewall
   during bootstrap. Temporarily omit the setup location block on that private
   endpoint, validate with `nginx -t`, reload and create the first administrator
   over HTTPS.
4. Restore the setup block, validate and reload. Verify that the setup endpoint
   returns 403 and that sign-in works before allowing team traffic.
