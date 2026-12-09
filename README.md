# memora-python-services

Python services used by the MEMORA backend (`memora-backend`). One folder, requirements file,
Dockerfile and image per service. Services run on the Mini PC in one Compose project, joined to
the external Docker network `memora-network`, with no host ports.

| Service | Folder | Image (GHCR, private) | Caller | Contract |
|---|---|---|---|---|
| Personalization processing worker | `services/personalization_worker` | `memora-personalization-worker` | Operations (PERSO-013) | `memora-backend/docs/api/personalization/processing-worker.md` |
| LightRAG consultation (F-11) | `services/lightrag` | `memora-lightrag` | Experience | `memora-backend/docs/plans/active/experience-lightrag-consultation.md` (plan, contract to follow) |

Rules:

- The contract lives in `memora-backend`. Change it there first.
- Services never write MEMORA databases. Storage is Garage (S3 API) with one access key per service. Exception: LightRAG keeps its own derived index (Qdrant, Neo4j, `/data` volume), rebuildable from the approved documents in Garage.
- `shared/` holds technical helpers only (logging, S3 client, secret check), no business logic.
- Never commit `.env` files or secrets.

Deploy: a push to `main` that changes a service builds its image and deploys it to the Mini PC
through this repository's self-hosted runner. Setup, manual deploy and rollback: `deploy/host/README.md`.
