# DistriSuite demo storage

`main.bicep` defines one Azure Storage account for the synthetic receiving demo. The template targets an existing resource group.

## Template

- `targetScope` limits the template to resource-group scope.
- `location` defaults to the resource group's region. Supply a different region if needed.
- `storage` defines a general-purpose v2 account with standard locally redundant storage (`Standard_LRS`). Its tags identify the project, demo environment and Bicep as the management tool.
- The name combines `distridemo` with the 13-character result of `uniqueString(resourceGroup().id)`. The same group produces the same 23-character name. Azure checks global availability at deployment.
- `storageAccountName` is the only output. A later publishing workflow can use it to select the account.

## Access and publication

The public endpoint accepts HTTPS with TLS 1.2 or newer. Anonymous blob access and Shared Key authorization are disabled. The Azure portal defaults to Microsoft Entra authorization. Users and automation need appropriate data permissions.

Separate tasks will enable static website hosting, upload the generated demo, assign RBAC roles and configure OIDC for automation. The static website endpoint serves public files independently of the blob access setting. Publish only reviewed synthetic content there. [Azure Storage static website access](https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-static-website)

## Local validation

Run from the project root with Azure CLI and Bicep installed.

```sh
az bicep lint --file infra/main.bicep
az bicep build --file infra/main.bicep --stdout
```

The build prints the ARM template to standard output. These local checks cover syntax, types and lint rules. Name availability, regional support and Azure Policy require separate validation in the target environment.
