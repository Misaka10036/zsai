# RAGFlow single-container installation

This image runs RAGFlow, the 智盛 portal, Seafile, a fresh Ollama installation,
MySQL, Valkey, Elasticsearch and object storage in one Linux container. It is a
fresh installation; no existing database, Seafile files or Ollama models are
included. The `image.tar` archive contains one application image.

On an amd64 Linux host with Docker, extract the bundle and run:

```bash
bash load-and-run.sh
```

The launcher creates a container named `zsre` and a new named volume,
`ragflow_single_data`, mounted at `/data`. It refuses an existing container or
volume with the selected names.
Set `RAGFLOW_CONTAINER_NAME` or `RAGFLOW_DATA_VOLUME` before running it to choose
other names. All databases, search indexes, uploaded files, Seafile files,
Ollama models and generated credentials persist in this volume.

Default host ports are 80 for RAGFlow, 18080 for 智盛, 8082 for Seafile, 9380
for the RAGFlow API and 9381 for its admin server. MySQL is published on
`127.0.0.1:3307`; the new Ollama API is published on `127.0.0.1:11435`.
Inside the container, RAGFlow
connects to MySQL on `127.0.0.1:3306` and Ollama on `http://127.0.0.1:11434`.
Set `SEAFILE_SERVER_HOSTNAME` to the address browsers use for Seafile; its
default is `172.20.1.131:8082`. A RAGFlow Seafile connection inside the
container can use `http://127.0.0.1:8082`.

The first start generates credentials in `/data/config/secrets.env`. Read that
file inside the container to obtain the 智盛 and Seafile administrator
passwords. The default 智盛 user is `admin`; the default Seafile administrator
email is `ragflow@localhost`. Configure `VIVARLY_RAGFLOW_API_KEY` with a
RAGFlow API key before using the portal's RAGFlow-backed functions. Export the
variable before creating the container; after generating a key in RAGFlow,
recreate the container using the update steps below.

Ollama starts with no models. Install a model after startup, for example:

```bash
docker exec -it zsre ollama pull <model-name>
```

For an NVIDIA GPU, install the NVIDIA Container Toolkit on the host and set
`OLLAMA_ENABLE_GPU=1` before running the launcher. CPU-only operation is the
default. Memory and disk needs depend on the selected models and workload.

For a later image update or an environment change, back up the named volume,
stop and remove the container, then run the new bundle's launcher with
`--reuse-data` and the **same** volume name and host settings. The option fails
if that volume does not exist, rather than creating an empty one. Do not remove
the volume. The persisted credentials and application data are reused.
