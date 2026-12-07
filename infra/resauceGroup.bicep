targetScope = 'subscription'

param env string
param region string
param location string

resource rg 'Microsoft.Resources/resourceGroups@2025-04-01' = {
  name: 'rg-azurenews-${env}-${region}'
  location: location
  tags: {
    environment: env
    managedBy: 'Bicep'
  }
}
