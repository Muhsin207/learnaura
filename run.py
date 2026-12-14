"""Development entry point.  Production: `gunicorn "app:create_app()"` (see README / Dockerfile)."""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    # Debug mode is opt-in: never enable it on a server reachable by others.
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG") == "1")
