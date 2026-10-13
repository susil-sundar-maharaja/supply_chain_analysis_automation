"""M7 placeholder page for the M8-owned AI Insights milestone."""

import streamlit as st

from supply_chain_analytics.dashboard.components import render_page_header


render_page_header("AI Insights", "")
st.info("AI-generated insights will be introduced in M8.", icon=":material/info:")
