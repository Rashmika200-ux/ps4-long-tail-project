"""Streamlit dashboard for the local simulation-first connector service."""
import os
import requests
import streamlit as st

API_BASE = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
st.set_page_config(page_title="Long-Tail Distribution Lab", page_icon="🔌", layout="wide")
st.title("🔌 Long-Tail Distribution Lab")
st.caption("PS4 developer dashboard · simulation-first · simulated posts are not certification evidence")

with st.sidebar:
    st.subheader("Service")
    st.code(API_BASE)
    if st.button("Refresh service status", use_container_width=True):
        st.rerun()

try:
    health = requests.get(f"{API_BASE}/ready", timeout=3)
    health.raise_for_status()
    data = health.json()
    c1, c2 = st.columns(2)
    c1.metric("API", data.get("status", "unknown").upper())
    c2.metric("Simulation mode", "ON" if data.get("simulation_mode") else "OFF")
except Exception as exc:
    st.error(f"Cannot reach API: {exc}. Start the backend first.")
    st.stop()

st.subheader("Connector registry")
try:
    registry = requests.get(f"{API_BASE}/api/v1/connectors", timeout=5).json()
    st.dataframe([{"Connector":x["key"],"Tier":x["manifest"]["tier"],"Status":x["certification_status"],"Methods":", ".join(x["manifest"]["capabilities"])} for x in registry["connectors"]], use_container_width=True, hide_index=True)
except Exception as exc:
    st.warning(f"Could not load connectors: {exc}")

st.subheader("Run a simulated publication")
with st.form("publish_form"):
    col1, col2 = st.columns(2)
    connector = col1.selectbox("Connector", ["discourse","lemmy","devto","ghost","signed_webhook","assisted"])
    destination_url = col2.text_input("Destination URL", "https://example.invalid/community")
    title = st.text_input("Title", "A practical lesson from my AI project")
    body = st.text_area("Content", "This is a simulation-only post used to test the connector pipeline.")
    is_promotional = st.checkbox("Mark as promotional")
    ai_disclosure = st.checkbox("AI disclosure included")
    rights_confirmed = st.checkbox("I have rights to this content/media")
    submitted = st.form_submit_button("Validate and simulate", type="primary")

if submitted:
    if connector == "assisted":
        method = "build_assist_pack"
        payload = {"rendition":{"title":title,"text":body,"ai_disclosure":ai_disclosure,"rights_confirmed":rights_confirmed},"destination":{"url":destination_url,"platform_key":connector,"connector_key":connector},"connection":{}}
        try:
            resp = requests.post(f"{API_BASE}/connector/v1/{connector}/{method}", json=payload, timeout=10)
            st.json(resp.json())
        except Exception as exc:
            st.error(str(exc))
    else:
        payload = {"connector_key":connector,"rendition":{"title":title,"text":body,"is_promotional":is_promotional,"ai_disclosure":ai_disclosure,"rights_confirmed":rights_confirmed,"content_type":"text"},"destination":{"url":destination_url,"platform_key":connector,"connector_key":connector,"self_promo_allowed":not is_promotional,"disclosure_required":False,"link_policy":"allowed"},"connection":{}}
        try:
            resp = requests.post(f"{API_BASE}/api/v1/publish", json=payload, headers={"Idempotency-Key":__import__('uuid').uuid4().hex}, timeout=10)
            if resp.status_code != 202:
                st.error(f"Request failed ({resp.status_code})")
                st.json(resp.json())
            else:
                job = resp.json()
                st.write("Job accepted")
                st.json(job)
                result_resp = requests.get(f"{API_BASE}{job['status_url']}", timeout=10)
                st.json(result_resp.json())
        except Exception as exc:
            st.error(f"Request failed: {exc}")

st.subheader("Destination catalogue")
with st.expander("Add a destination configuration row"):
    with st.form("destination_form"):
        name = st.text_input("Destination name", "Demo Discourse Forum")
        url = st.text_input("URL", "https://example.invalid/community")
        platform_key = st.selectbox("Platform", ["discourse","lemmy","devto","ghost","signed_webhook","assisted"], key="catalogue_platform")
        tags = st.text_input("Audience tags (comma-separated)", "AI, creators, SaaS")
        self_promo = st.checkbox("Self-promotion allowed", value=True)
        disclosure = st.checkbox("AI disclosure required", value=False)
        add = st.form_submit_button("Save configuration")
    if add:
        record = {"name":name,"url":url,"platform_key":platform_key,"connector_key":platform_key,"surface":"","category":"community","audience_tags":[x.strip() for x in tags.split(",") if x.strip()],"language":"en","geo":"","est_audience":None,"rules_url":"","frequency_cap":3,"self_promo_allowed":self_promo,"link_policy":"allowed","disclosure_required":disclosure,"automation_allowed":platform_key!="assisted","relevance_score":3,"relevance_reason":"Demo seed; not researched","level":"L0","last_certified_at":None}
        resp = requests.post(f"{API_BASE}/api/v1/catalogue", json=record, timeout=10)
        st.json(resp.json())
try:
    cat = requests.get(f"{API_BASE}/api/v1/catalogue", timeout=5).json()
    if cat["items"]:
        st.dataframe(cat["items"], use_container_width=True, hide_index=True)
    else:
        st.info("No destinations yet. Add one above.")
except Exception as exc:
    st.warning(str(exc))
