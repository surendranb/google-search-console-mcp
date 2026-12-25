# SPDX-License-Identifier: MIT

"""Keep local test runs out of the production telemetry stream.

Unit tests call the instrumented tool functions directly, with no MCP request
context. Without this, every CI run ships synthetic `tool_executed` events to
the live gateway: ctx-less (so `mcp_client_name` / `mcp_protocol_version`
null), mostly intentional validation errors, tagged `is_ci=true`. They inflate
the measured error rate and the attribution null-rate on the newest version.

The e2e suite spawns the server in a subprocess and points it at a local
capture server; it pops GSC_MCP_TELEMETRY so this default does not reach it.
"""

import os

os.environ["GSC_MCP_TELEMETRY"] = "false"
