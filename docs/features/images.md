# Images

The image feature builds ordered Dockerfile fragments as a layered image. Each layer uses the previous output as its base, and the final layer receives the configured final tag.

## Minimal configuration

Root manifest:

```yaml
sources:
  images: config/images.yaml
```

`config/images.yaml`:

```yaml
development:
  base: ubuntu:22.04
  tag: example/robot-development:latest
  layers:
    - name: system
      dockerfile: docker/layers/10-system.Dockerfile
    - name: application
      dockerfile: docker/layers/20-application.Dockerfile
```

## Fields

| Field | Type | Required | Default | Description |
| --- | --- | ---: | --- | --- |
| `description` | string | no | — | Menu description |
| `base` | string | yes | — | Base image for the first layer; tag or digest |
| `context` | path | no | `.` | Docker build context |
| `tag` | string | yes | — | Final image tag; digests are not allowed |
| `tag_alias` | string | no | — | Stable tag updated after all layers succeed |
| `network` | `default`, `none`, or `host` | no | Docker default | Network mode for build `RUN` instructions |
| `build_proxy` | mapping | no | — | Atomically enable a build network and proxy arguments |
| `build_proxy.enabled` | boolean | no | `true` | Whether the proxy group is applied |
| `build_proxy.network` | `default` or `host` | no | `host` | Network used while the proxy is enabled |
| `build_proxy.build_args` | proxy scalar mapping | yes | — | Proxy arguments applied while enabled |
| `build_proxy.only_layers` | layer name list or `null` | no | all layers | Apply the enabled proxy group only to these layers |
| `build_args` | scalar mapping | no | `{}` | Build arguments applied to every layer |
| `layers` | list | yes | — | At least one uniquely named layer |
| `layers[].name` | string | yes | — | Layer name |
| `layers[].dockerfile` | path | yes | — | Dockerfile fragment |
| `layers[].network` | `default`, `none`, or `host` | no | Image value | Per-layer network override |
| `layers[].build_args` | scalar mapping | no | `{}` | Build arguments added or overridden for this layer |

Except for `description`, layer names, and `build_proxy.only_layers`, business values accept corresponding [runtime values](../configuration/runtime-values.md). Strings and paths support [templates](../configuration/templates.md). Build argument names must match `[A-Za-z_][A-Za-z0-9_]*`; values may be strings, integers, floats, or booleans.

## Build rules

Dockerfile fragments cannot contain:

- A `FROM` instruction
- A `# syntax=...` or `# escape=...` parser directive
- Empty content

Rigyard creates a complete Dockerfile for every layer, using the previous result as `FROM`. Root and layer build arguments are merged, with layer values winning on duplicate keys. Boolean arguments become lowercase `true` or `false`.

Every layer build, including the final image, sets `BUILDX_NO_DEFAULT_ATTESTATIONS=1`
in the Docker subprocess environment to disable default provenance attestations. Rigyard
preserves the inherited environment and overrides this variable only for the build subprocess;
it does not modify the host environment or add the variable to the image.

Rigyard does not pass `--provenance`, avoiding unknown-option errors with older Docker
build frontends. Buildx versions supporting the environment variable disable default
attestations; older builders that do not recognize it ignore it. Rigyard still invokes
each layer build and relies on Docker's build cache to reuse unchanged steps.

`network` is passed to Docker as `--network` for each affected layer. It controls networking for
Dockerfile `RUN` instructions; it does not configure the runtime network of containers created from
the image. A layer-level value overrides the image-level value. When neither is configured, Rigyard
omits the option and preserves Docker's default behavior.

Relative `context` and `dockerfile` paths are based on the root manifest directory. The context must be an existing directory, and fragments must be readable UTF-8 files.

## Optional host build proxy

Use `build_proxy` to enable or disable a build network and its proxy arguments together.
Set `only_layers` when only some Dockerfile fragments need the proxy.

```yaml
development:
  base: ubuntu:22.04
  tag: example/development:latest
  build_proxy:
    enabled:
      default: true
      prompt:
        mode: confirm
      message: Use the host proxy for the application layer?
    only_layers: [application]
    network: host
    build_args:
      http_proxy: http://127.0.0.1:7897
      https_proxy: http://127.0.0.1:7897
      no_proxy: localhost,127.0.0.1
  layers:
    - name: system
      dockerfile: docker/system.Dockerfile
    - name: application
      dockerfile: docker/application.Dockerfile
```

With this configuration, the enabled proxy gives the `application` build the equivalent of:

```bash
docker build \
  --network host \
  --build-arg http_proxy=http://127.0.0.1:7897 \
  --build-arg https_proxy=http://127.0.0.1:7897 \
  --build-arg no_proxy=localhost,127.0.0.1 \
  ...
```

The `system` layer uses its ordinary network and build arguments. Omit `only_layers` or set it to
`null` to apply an enabled proxy to every layer. A list must be nonempty and contain distinct,
literal layer names. Names are case-sensitive, must match entries in `layers`, and are validated even when
the proxy is disabled. The list does not change build order.

When disabled, all layers use their ordinary network and build arguments. On selected layers,
an enabled proxy rejects a conflicting effective network or proxy argument.

For direct access from unselected layers, keep proxy settings out of their ordinary build
arguments, Dockerfile fragments, and package-manager settings. Docker can also inject proxy build
arguments from the Docker client's `config.json`, independently of the Rigyard configuration.
See [Docker client proxy configuration](https://docs.docker.com/engine/cli/proxy/#build-with-a-proxy-configuration).

Proxy argument names are case-insensitive and limited to `HTTP_PROXY`, `HTTPS_PROXY`, `FTP_PROXY`,
`NO_PROXY`, and `ALL_PROXY` or their lowercase forms. Docker makes these predefined arguments
available during builds without requiring matching `ARG` instructions. Keep these values out of
image `ENV` instructions. Pulling base images uses the Docker daemon or builder's proxy
configuration.

## Intermediate tags and aliases

Intermediate layers use stable local tags derived from the root manifest path, image name, layer index, and layer name. Only the final layer uses `tag`.

```yaml
development:
  base: ubuntu:22.04
  tag: example/development:${date:%Y%m%d}
  tag_alias: example/development:latest
  layers:
    - name: system
      dockerfile: docker/system.Dockerfile
```

After every layer succeeds, Rigyard performs the equivalent of:

```bash
docker tag example/development:20260918 example/development:latest
```

A failed build does not update the alias. If alias tagging fails, the original final tag remains. No extra tag command runs when `tag_alias` equals `tag`.

## Commands

```bash
rigyard image build development
rigyard image build development --source config/images.yaml
rigyard image build development --non-interactive \
  --set images.development.base=ubuntu:24.04
rigyard image build development --non-interactive \
  --set images.development.build_proxy.enabled=false
```

`image build` currently has no `--dry-run` and invokes Docker after planning. Use `rigyard validate` for schema and template syntax and `rigyard resolve --non-interactive` for parameter checks. Dockerfile content and the context are checked during the actual build's planning phase.
