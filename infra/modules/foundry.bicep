param env string
param region string
param location string

resource aif 'Microsoft.CognitiveServices/accounts@2026-07-01' = {
  name: 'aif-azurenews-${env}-${region}'
  location: location
  sku: {
    name: 'S0'
  }
  kind: 'AIServices'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    customSubDomainName: 'aif-azurenews-${env}-${region}'
    allowProjectManagement: true
    publicNetworkAccess: 'Enabled'
  }
}

resource proj 'Microsoft.CognitiveServices/accounts/projects@2026-07-01' = {
  parent: aif
  name: 'proj-azurenews-${env}-${region}'
  location: location
  identity: {
    type: 'SystemAssigned'
  }
}

resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2026-07-01' = {
  parent: aif
  name: 'translation'
  sku: {
    name: 'DataZoneStandard'
    capacity: 20
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-5.4-mini'
      version: '2026-03-17'
    }
    versionUpgradeOption: 'OnceCurrentVersionExpired'
    raiPolicyName: 'Microsoft.DefaultV2'
    deploymentState: 'Running'
  }
  dependsOn: [
    proj
  ]
}

output foundryEndpoint string = aif.properties.customSubDomainName
output foundryName string = aif.name
