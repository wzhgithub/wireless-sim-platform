---
status: accepted
---

# The platform is installed by one command, with a GPU, on Kubernetes

The platform had no installer. Putting it on a server took six steps by hand, and what was installed never used the server's GPU: the image held neither Sionna RT nor PyTorch, the Compose file handed the gateway no device, and a job that asked for Sionna RT fell back without a word to the built-in ray caster, leaving the reason in a file's metadata. The owner asked for a deployment by one command on Linux with an NVIDIA GPU. The decision is one installer for an x86_64 server with an NVIDIA GPU that runs Kubernetes. It installs the platform, upgrades it, backs its store up and restores it, and says whether the platform is healthy, on a server that can reach the internet and on one that cannot. The image is built in two variants, with and without the GPU stack. The containerized `ns-3 + 5G-LENA` engine runs as a service of its own beside the gateway. The owner's DGX Spark is not a host of the platform but the machine from which scenarios are submitted. The questions put to the owner and the owner's answers are in `docs/design/redesign-deploy-ntn-grill.md` (Q4, Q13 to Q16, Q26, Q27, Q41 to Q43, Q47, Q48).

## The Decision

- **One command, four acts.** The same command installs the platform and upgrades it, keeping the store. It creates the first administrator from a secret and registers the preset bundles the platform ships with. The same tool backs the store up, restores it, and reports whether the platform is healthy.
- **Kubernetes, without Helm.** The installer writes the Kubernetes objects from one short settings file and applies them with kubectl. The gateway runs as one replica, with the store on a volume that one pod alone mounts. It is reached through a node port unless the settings name another way.
- **Offline or online.** The installer runs on a server that cannot reach the internet as well as on one that can. Images reach the nodes of the cluster in either of two ways: imported into each node's runtime, or pushed to a registry the cluster can reach. The installer's precheck finds which is possible. The engine image is named by the digest it had when it was built, and the installer records that digest.
- **The GPU.** The gateway's pod asks for a GPU and waits for a node that has one. The precheck reports the driver's version, whether the cluster offers `nvidia.com/gpu`, and everything else the installation needs, before anything is changed. With the owner's confirmation the installer installs the NVIDIA device plugin and the NVIDIA container toolkit when either is missing. It never installs a driver, and it stops when the driver is older than the GPU stack needs, which is 595.45.04, or 580 in compatibility mode.
- **Two variants of one image.** One Dockerfile builds an image without the GPU stack and one with it. The second adds the `sionna` extra — Sionna RT, Mitsuba, Dr.Jit, PyTorch and their CUDA libraries — and the LLVM library that Dr.Jit needs. Neither variant carries the development tools. The installer chooses by whether a GPU is present, so a server without one is installed by the same command.
- **Sionna RT first, AI inference second.** The first step makes Sionna RT the tracer of coverage fields and of channel traces wherever the GPU variant runs. The second step gives the inference pool real work: a control policy trained beforehand and run in batch on the GPU, its weights stored by content digest so that a run repeats, and an interface by which the owner's own models are plugged in.
- **What a number says about itself.** The fallback to the built-in ray caster stays, so that one scenario still runs on a laptop and on a GPU server. It stops being silent. A coverage field, a link and a metric each show what computed them. A `RunManifest` records the GPU, the CUDA version and the tracer. A scenario may require Sionna RT, and is then refused on a host that lacks it.
- **The second engine as a service.** The containerized engine is no longer started by the gateway, once for each run. It runs beside the gateway as a service of its own: in Kubernetes a separate deployment, without a network and without a service-account token; under Docker Compose a service that publishes no port. The engine and the gateway exchange files through a work directory that both mount. The engine serves several runs at once, as many as the gateway's limit on jobs allows.
- **Restarts and upgrades.** When the gateway starts again, it marks as interrupted by a restart the jobs that were running when it stopped. They may be submitted again, or resumed from the last checkpoint. Before an upgrade the installer copies the store. A rollback starts the previous images on that copy and keeps the store that the newer version wrote as an archive, so that no record is lost. A gateway refuses to open a store that a newer version wrote.
- **The DGX Spark writes, the server runs.** On the DGX Spark only the Python environment, the command line and the tests are installed, without the GPU stack and without containers. It reaches the server's `Remote Job Gateway` over the network and submits its jobs there.
- **Who tries it.** The engineer has no access to the owner's cluster. The owner runs the precheck and the installer and returns what they print. Both are therefore written to explain themselves: the precheck reads and changes nothing and reports in one text, and the installer says at a failure what failed and what to do next.

## Considered Options

- **Keep the six manual steps and add a GPU to the Compose file (rejected):** it leaves the build on each server, the first administrator to be typed in by hand, and the preset bundles to be registered one by one.
- **Helm (not taken):** it asks the cluster for one more tool. The installer renders the objects itself.
- **Docker Compose as the way for the server (not taken):** the owner's server runs Kubernetes. Compose remains supported, with the GPU requested, for an x86_64 server that has no Kubernetes.
- **Kubernetes alone (not taken):** it would leave a server without Kubernetes with no way to install.
- **A container or a pod for each run, started by the gateway (rejected):** it needs the host's container-engine socket inside the gateway's container, or the right to create pods, which lets its holder read every secret of the namespace. The gateway serves a console to signed-in users.
- **The engine's program inside the gateway's image (rejected):** ADR-0013 keeps the engine's GNU GPL licence out of the gateway's image by giving the engine an image of its own.
- **A GPU service apart from the gateway (not taken):** it is more to build. Two variants of one image keep one set of settings.
- **Refuse a job that needs Sionna RT where it is missing (not taken):** ADR-0013 lets one scenario run on a laptop and on a GPU server. The fallback stays, and is shown.
- **AI inference in the same step as Sionna RT (not taken):** the inference pool has no policy to run today. It comes second, with a trained one.
- **The DGX Spark as a GPU host of the platform (not taken):** the PyTorch release the lock file pins is not built for its GPU's compute capability, 12.1, and its driver is below the least version the CUDA line asks for.
- **An engineer with access to the cluster (not taken):** the owner chose to run the precheck and the installer.

## Consequences

- ADR-0013 is amended on one point. It ran the containerized engine as one container for each run, started by the gateway. The engine is now a service that outlives runs. The rest of that decision stands: the engine keeps an image of its own, its licence stays out of the platform by the boundary between processes, and a job that asks for it is never run on the Python engine in its place.
- Four defects are repaired before the installer is built. The image of the containerized engine does not build as its Dockerfile stands. The engine's runner answers the request for its capability manifest in a form the platform's protocol does not expect. The gateway's command line has no setting by which a host names the engine. And the Sionna RT adapter calls two things that sionna-rt 2.2.1 does not have, so that it always falls back.
- `wsim gateway serve` takes settings for the engine service and for a certificate and its key. The engine's runner serves several runs, where today it takes one seed on its command line and serves one run.
- The GPU variant of the image is about 3.3 GB larger in downloads than the one without it, which is why the offline package is part of the decision and not an afterthought.
- The images are built for x86_64 only. The DGX Spark needs none of them.
- `deploy/kubernetes/gateway.yaml`, which was never run on a cluster, gives way to what the installer renders. `deploy/README.md` is written again around the one command. The Compose file requests a GPU.
- The store carries a mark of the version that wrote it, so that a gateway can refuse one written by a newer version.
- The gateway reports a GPU only through PyTorch. It keeps doing so, and what it reports is now written into each run's manifest.
- ADR-0009's shared pool of GPU inference, which today bounds threads and dispatches nothing to a device, receives real work in the second step.
- The acceptance of this line rests on two records that only the owner's machines can produce: a successful installation on the server, and a job submitted from the DGX Spark.
