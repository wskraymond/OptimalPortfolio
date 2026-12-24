"""Start backend/Server.py inside Docker on 127.0.0.1:5000 (container-internal only)."""
import os
import sys

ROOT = "/workspaces/OptimalPortfolio"
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "backend"))
sys.path.insert(0, os.path.join(ROOT, "twsapi_macunix/IBJts/source/pythonclient"))
os.chdir(ROOT)

import Server  # noqa: E402

if __name__ == "__main__":
    Server.pre_start_init()
    Server.socketio.run(Server.app, host="127.0.0.1", port=5000, debug=False, allow_unsafe_werkzeug=True)
