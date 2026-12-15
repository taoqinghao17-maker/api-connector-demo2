"""Shared timeout policy for HTTP, exploration, and connector debugging.

Socket timeouts bound network inactivity; parent workers enforce wall-clock
budgets across all calls, pagination, parsing, and retries.
"""
HTTP_REQUEST_TIMEOUT_SECONDS = 60
AI_PROBE_TIMEOUT_SECONDS = 180
DEBUG_TIMEOUT_SECONDS = 300
SYNC_TIMEOUT_SECONDS = 600
