"""Streamlit dashboard for the local simulation-first connector service."""
from __future__ import annotations

import os
import time
import uuid
from typing import Any

import requests
import streamlit as st

API_BASE = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
CONNECTORS = ["discourse", "lemmy", "devto", "ghost", "signed_webhook", "assisted"]

st.set_page_config(page_title="Long-Tail Distribution Lab", page_icon="🔌", layout="wide")
st.title("🔌 Long-Tail Distribution Lab")
st.caption("PS4 developer dashboard · simulation-first · simulated posts are not certification evidence")

with st.sidebar:
    st.subheader("Service")
    st.code(API_BASE)
    if st.button("Refresh service status", width="stretch"):
        st.rerun()

try:
    ready_response = requests.get(f"{API_BASE}/ready", timeout=3)
    ready_response.raise_for_status()
    ready = ready_response.json()
    top_left, top_right = st.columns(2)
    top_left.metric("API", str(ready.get("status", "unknown")).upper())
    top_right.metric("Simulation mode", "ON" if ready.get("simulation_mode") else "OFF")
except requests.RequestException as exc:
    st.error(f"Cannot reach API: {exc}. Start the backend first.")
    st.stop()

st.subheader("Connector registry")
try:
    registry_response = requests.get(f"{API_BASE}/api/v1/connectors", timeout=5)
    registry_response.raise_for_status()
    registry = registry_response.json()
    st.dataframe(
        [{"Connector": item["key"], "Tier": item["manifest"]["tier"],
          "Status": item["certification_status"], "Methods": ", ".join(item["manifest"]["capabilities"])}
         for item in registry["connectors"]],
        width="stretch", hide_index=True,
    )
except (requests.RequestException, KeyError, TypeError) as exc:
    st.warning(f"Could not load connectors: {exc}")

st.subheader("Run a simulated publication")
st.info("This form only uses the local simulation path. It does not post to real communities and does not certify a connector.")
with st.form("publish_form"):
    col1, col2 = st.columns(2)
    connector = col1.selectbox("Connector", CONNECTORS)
    destination_url = col2.text_input("Destination URL", "https://example.invalid/community")
    title = st.text_input("Title", "A practical lesson from my AI project")
    body = st.text_area("Content", "This is a simulation-only post used to test the connector pipeline.")

    st.markdown("**Content properties**")
    post_col1, post_col2, post_col3 = st.columns(3)
    is_promotional = post_col1.checkbox("This post is promotional")
    ai_disclosure = post_col2.checkbox("AI disclosure is included in the post")
    ai_generated = post_col3.checkbox("Content/media is AI-generated")
    rights_confirmed = st.checkbox("I own this content/media or have permission/licensing to use it")

    st.markdown("**Destination rules (separate from the post properties above)**")
    rule_col1, rule_col2 = st.columns(2)
    self_promo_allowed = rule_col1.checkbox("Destination allows self-promotion", value=True)
    disclosure_required = rule_col2.checkbox("Destination requires AI-content disclosure", value=False)
    link_policy = st.selectbox("Destination link policy", ["allowed", "no_links", "canonical_only"])
    canonical_url = st.text_input("Canonical URL (used only for canonical_only)", "")
    use_frequency_cap = st.checkbox("Enforce a weekly frequency cap", value=True)
    frequency_cap = st.number_input("Maximum posts per rolling week", min_value=0, max_value=10000, value=3, step=1,
                                    disabled=not use_frequency_cap)
    automation_allowed = st.checkbox("Destination permits automated posting", value=(connector != "assisted"))
    submitted = st.form_submit_button("Validate and simulate", type="primary")

if submitted:
    rendition = {
        "title": title,
        "text": body,
        "is_promotional": is_promotional,
        "ai_disclosure": ai_disclosure,
        "ai_generated": ai_generated,
        "rights_confirmed": rights_confirmed,
        "content_type": "text",
    }
    destination: dict[str, Any] = {
        "url": destination_url,
        "platform_key": connector,
        "connector_key": connector,
        "self_promo_allowed": self_promo_allowed,
        "disclosure_required": disclosure_required,
        "link_policy": link_policy,
        "canonical_url": canonical_url,
        "automation_allowed": automation_allowed,
    }
    if use_frequency_cap:
        destination["frequency_cap"] = int(frequency_cap)
        destination["frequency_window_seconds"] = 7 * 24 * 60 * 60

    if connector == "assisted":
        try:
            response = requests.post(
                f"{API_BASE}/connector/v1/assisted/build_assist_pack",
                json={"rendition": rendition, "destination": destination, "connection": {}}, timeout=10,
            )
            st.write(f"HTTP {response.status_code}")
            st.json(response.json())
        except requests.RequestException as exc:
            st.error(f"Request failed: {exc}")
    else:
        payload = {"connector_key": connector, "rendition": rendition, "destination": destination, "connection": {}}
        key = uuid.uuid4().hex
        try:
            response = requests.post(
                f"{API_BASE}/api/v1/publish", json=payload,
                headers={"Idempotency-Key": key}, timeout=10,
            )
            if response.status_code != 202:
                st.error(f"Request failed ({response.status_code})")
                st.json(response.json())
            else:
                job = response.json()
                st.success("Job accepted")
                st.json(job)
                final_job: dict[str, Any] | None = None
                # Poll briefly because the required API returns a job ID, not an assumed instant result.
                for _ in range(25):
                    poll = requests.get(f"{API_BASE}{job['status_url']}", timeout=5)
                    poll.raise_for_status()
                    final_job = poll.json()
                    if final_job.get("status") in {"succeeded", "failed"}:
                        break
                    time.sleep(0.2)
                st.subheader("Job outcome")
                st.json(final_job or {"warning": "Job did not reach a terminal state during the short polling window."})
        except (requests.RequestException, KeyError, ValueError) as exc:
            st.error(f"Request failed: {exc}")

st.subheader("Destination catalogue")
with st.expander("Add a destination configuration row"):
    with st.form("destination_form"):
        name = st.text_input("Destination name", "Demo Discourse Forum")
        url = st.text_input("URL", "https://example.invalid/community")
        platform_key = st.selectbox("Platform", CONNECTORS, key="catalogue_platform")
        tags = st.text_input("Audience tags (comma-separated)", "AI, creators, SaaS")
        catalog_self_promo = st.checkbox("Self-promotion allowed", value=True, key="catalog_self_promo")
        catalog_disclosure = st.checkbox("AI disclosure required", value=False, key="catalog_disclosure")
        catalog_link_policy = st.selectbox("Link policy", ["allowed", "no_links", "canonical_only"], key="catalog_link_policy")
        catalog_cap_enabled = st.checkbox("Set weekly frequency cap", value=True, key="catalog_cap_enabled")
        catalog_cap = st.number_input("Weekly post limit", min_value=0, max_value=10000, value=3, step=1, disabled=not catalog_cap_enabled)
        automation_allowed_catalog = st.checkbox("Automated publishing permitted", value=(platform_key != "assisted"), key="catalog_automation")
        add = st.form_submit_button("Save configuration")
    if add:
        record = {
            "name": name, "url": url, "platform_key": platform_key, "connector_key": platform_key,
            "surface": "", "category": "community",
            "audience_tags": [value.strip() for value in tags.split(",") if value.strip()],
            "language": "en", "geo": "", "est_audience": None, "rules_url": "",
            "frequency_cap": int(catalog_cap) if catalog_cap_enabled else None,
            "frequency_window_seconds": 7 * 24 * 60 * 60,
            "self_promo_allowed": catalog_self_promo, "link_policy": catalog_link_policy,
            "disclosure_required": catalog_disclosure, "automation_allowed": automation_allowed_catalog,
            "relevance_score": 3, "relevance_reason": "Demo seed; not researched", "level": "L0",
            "last_certified_at": None,
        }
        try:
            response = requests.post(f"{API_BASE}/api/v1/catalogue", json=record, timeout=10)
            st.write(f"HTTP {response.status_code}")
            st.json(response.json())
        except requests.RequestException as exc:
            st.error(f"Could not save destination: {exc}")

try:
    catalogue_response = requests.get(f"{API_BASE}/api/v1/catalogue", timeout=5)
    catalogue_response.raise_for_status()
    catalogue = catalogue_response.json()
    if catalogue["items"]:
        st.dataframe(catalogue["items"], width="stretch", hide_index=True)
    else:
        st.info("No destinations yet. Add one above.")
except (requests.RequestException, KeyError, TypeError) as exc:
    st.warning(f"Could not load catalogue: {exc}")
