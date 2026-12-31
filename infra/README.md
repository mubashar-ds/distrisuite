# DistriSuite demo storage

The [Cloudflare Worker](cloudflare/README.md) fetches the INV-104 report from the Azure static website and serves it at [distrisuite.mubashar.tech/index.html](https://distrisuite.mubashar.tech/index.html). It does not depend on the interactive demonstration, which has its own [template](container-app.bicep) and [guide](../docs/hosted-demo-deployment.md).

## Deployment

[main.bicep](main.bicep) provisions one `StorageV2` account with `Standard_LRS` redundancy in an existing resource group. It defaults to the group's region, derives the account name from the group ID and outputs only `storageAccountName`.

Three steps are done separately with the Azure CLI: enabling static website hosting, assigning the `Storage Blob Data Contributor` role at the `$web` container scope through Azure RBAC and uploading `dist/index.html` to `$web`. The site uses `index.html` as its index document.

Automated publishing and OpenID Connect (OIDC) authentication for CI are planned. The current workflow validates the template and builds the dashboard without deploying it.

## Access and security

The account requires HTTPS with TLS 1.2 or newer. Shared Key authorization and anonymous blob access are disabled. The Azure portal defaults to Microsoft Entra authorization. Uploads require appropriate data permissions.

The [Azure static website endpoint](https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-static-website) remains public even with anonymous blob access disabled. Direct requests bypass the Worker's security headers. Publish only reviewed synthetic content to `$web`.

Compare the build checksum with the file served by Azure. Cloudflare can add an Insights script tag to the public response. The Worker's Content Security Policy blocks that script.

## Local validation

Run from the project root with Azure CLI and Bicep installed.

```sh
az bicep lint --file infra/main.bicep
az bicep build --file infra/main.bicep --stdout
```

The build prints the ARM template to standard output. These local checks cover syntax, types and lint rules. Name availability, regional support and Azure Policy require separate validation in the target environment.
