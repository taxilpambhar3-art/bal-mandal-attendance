import os
import uvicorn


if __name__ == "__main__":
    raw_port = (os.environ.get("PORT") or "8000").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 8000
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)
