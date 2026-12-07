param env string
param region string
param location string

param githubAccount string
param githubRepositoryId string

resource uamiDeploy 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-azurenews-deploy-${env}-${region}'
  location: location
}

resource oidc 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = {
  parent: uamiDeploy
  name: 'github-azurenews-${env}'
  properties: {
    issuer: 'https://token.actions.githubusercontent.com'
    subject: 'repo:${githubAccount}/azure-news-notifier@${githubRepositoryId}:environment:${env}'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

output principalId string = uamiDeploy.properties.principalId
