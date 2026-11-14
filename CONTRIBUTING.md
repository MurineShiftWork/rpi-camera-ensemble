## Contributing

Contributions are welcome for bug fixes, new features, and documentation improvements.

If you are not sure where to start, check out the [issues](https://github.com/MurineShiftWork/rpi-camera-ensemble/issues).

Please get in touch via [email](mailto:code@rollik.me) for other queries.

## Agent API schema

`openapi.json` is the agent API's OpenAPI schema; a test fails when the code
generates a different one. After an intended API change, regenerate it from the
repository root and commit it with the change:

```bash
python -m rpi_camera_ensemble.agent.api.openapi openapi.json
```

If a request model changed, also bump `API_SCHEMA_VERSION` in
`rpi_camera_ensemble/__init__.py`: the conductor refuses an agent that reports
another version.
