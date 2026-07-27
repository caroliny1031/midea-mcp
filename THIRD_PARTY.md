# Third-party components and research

The runtime LAN protocol backend is `midea-local==6.11.1`, distributed under
the MIT License. It is used as a library and is not vendored into this project.

The following Home Assistant projects were studied to understand device
discovery, cloud inventory/control payloads, capability mapping, and operational
failure modes. No source files from them are copied into this repository:

- `wuwentao/midea_ac_lan` (MIT)
- `sususweet/midea_auto_cloud` (Apache-2.0)
- `hasscc/meiju` (Apache-2.0)

`Do1e/mijia-mcp` was unavailable from GitHub when this project was created.
