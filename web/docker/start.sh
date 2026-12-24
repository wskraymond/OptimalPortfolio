#!/bin/sh
# Runs the backend (internal) and the login web app (port 8080) in one container.
set -e
python /workspaces/OptimalPortfolio/web/docker/run_backend.py &
exec python /workspaces/OptimalPortfolio/web/app.py
