# Worker

The production worker entrypoint is currently `python -m app.worker` from the API image.

This folder exists to keep deployment topology explicit. As the system grows, worker-specific process managers, queue consumers, and cloud deployment descriptors should live here while continuing to import the shared pipeline services from `apps/api/app/services`.

