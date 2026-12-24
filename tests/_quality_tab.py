"""Render the Quality tab with Flask's static endpoint and versioned assets."""
from pathlib import Path

from flask import Flask, render_template


def render_evals_tab() -> str:
    package = Path(__file__).resolve().parents[1] / "clawmetry"
    app = Flask(__name__, template_folder=str(package / "templates"),
                static_folder=str(package / "static"), static_url_path="/static")
    with app.test_request_context("/"):
        return render_template("tabs/evals.html", version="unit-fixture", asset_version="unit-fixture")
