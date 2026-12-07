param env string
param region string
param location string

resource law 'Microsoft.OperationalInsights/workspaces@2026-03-01' = {
  name: 'log-azurenews-${env}-${region}'
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
  }
}

resource appi 'microsoft.insights/components@2020-02-02' = {
  name: 'appi-azurenews-${env}-${region}'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
    IngestionMode: 'LogAnalytics'
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
  }
}

output appInsightsConnectionString string = appi.properties.ConnectionString

output logAnalyticsName string = law.name
output workspaceId string = law.properties.customerId
output appInsightsName string = appi.name
