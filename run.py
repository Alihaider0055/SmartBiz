"""Local development server:  python run.py  ->  http://127.0.0.1:5000"""
import os

from smartbiz import app

if __name__ == "__main__":
    app.run(host=os.getenv("SMARTBIZ_HOST", "127.0.0.1"), port=int(os.getenv("SMARTBIZ_PORT", "5000")),
            debug=os.getenv("SMARTBIZ_DEBUG", "0") == "1")
