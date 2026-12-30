@description('Region for new resources. Azure for Students may restrict the choice.')
param location string = resourceGroup().location

@description('Container app name. It becomes the first label of the generated address.')
@minLength(2)
@maxLength(32)
param appName string = 'distrisuite-demo'

@description('Published image, pinned by digest, for example ghcr.io/owner/name@sha256:...')
param image string

@description('Optional custom host name, for example demo.example.com. Set it before binding the certificate.')
param customDomain string = ''

@description('Resource ID of the managed certificate. Set it once bound, or a later deployment removes the binding.')
param certificateId string = ''

@description('Simultaneous visitor workspaces. Measured with four at 1 vCPU and 2 GiB.')
@minValue(1)
@maxValue(4)
param capacity int = 4

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${appName}-logs'
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    workspaceCapping: {
      dailyQuotaGb: json('0.1')
    }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: '${appName}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

var generatedOrigin = 'https://${appName}.${environment.properties.defaultDomain}'

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: appName
  location: location
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        allowInsecure: false
        targetPort: 8080
        transport: 'http'
        customDomains: empty(certificateId)
          ? []
          : [
              {
                name: customDomain
                certificateId: certificateId
                bindingType: 'SniEnabled'
              }
            ]
      }
    }
    template: {
      terminationGracePeriodSeconds: 30
      containers: [
        {
          name: 'demo'
          image: image
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
          env: [
            {
              name: 'DISTRI_DEMO_ORIGINS'
              value: empty(customDomain) ? generatedOrigin : '${generatedOrigin},https://${customDomain}'
            }
            {
              name: 'DISTRI_DEMO_TRUST_FORWARDED'
              value: 'true'
            }
            {
              name: 'DISTRI_DEMO_CAPACITY'
              value: string(capacity)
            }
          ]
          probes: [
            {
              type: 'Startup'
              httpGet: {
                path: '/health/ready'
                port: 8080
              }
              periodSeconds: 2
              failureThreshold: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/health/ready'
                port: 8080
              }
              periodSeconds: 10
              timeoutSeconds: 3
            }
            {
              type: 'Liveness'
              httpGet: {
                path: '/health/live'
                port: 8080
              }
              periodSeconds: 20
              timeoutSeconds: 5
              failureThreshold: 6
            }
          ]
        }
      ]
      scale: {
        // Workspaces live inside one replica. A second replica could not see them.
        minReplicas: 0
        maxReplicas: 1
        // Matches the 15-minute idle limit so a returning visitor finds their workspace.
        cooldownPeriod: 900
        rules: [
          {
            name: 'http'
            http: {
              metadata: {
                concurrentRequests: '100'
              }
            }
          }
        ]
      }
    }
  }
}

output origin string = generatedOrigin
output host string = app.properties.configuration.ingress.fqdn
output domainVerification string = app.properties.customDomainVerificationId
