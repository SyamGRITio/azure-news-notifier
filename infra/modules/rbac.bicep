// 権限を付与する対象リソース
param functionName string
param storageAccountName string
param keyVaultName string
param foundryName string
param logAnalyticsName string

// 権限を受けるマネージドID
param functionPrincipalId string
param logicAppPrincipalId string
param oidcPrincipalId string

// シークレットの管理権限を付与する操作ユーザーのオブジェクトID
param operatorPrincipalId string

param roleIds object

// 対象リソースの参照
resource functionApp 'Microsoft.Web/sites@2024-11-01' existing = {
  name: functionName
}

resource storageAccount 'Microsoft.Storage/storageAccounts@2026-06-01' existing = {
  name: storageAccountName
}

resource keyVault 'Microsoft.KeyVault/vaults@2026-05-15' existing = {
  name: keyVaultName
}

resource foundry 'Microsoft.CognitiveServices/accounts@2026-07-01' existing = {
  name: foundryName
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2026-03-01' existing = {
  name: logAnalyticsName
}

// ロールの完全なリソースID
var generateRoleIds = {
  websiteContributor: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.websiteContributor)
  storageBlobDataOwner: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.storageBlobDataOwner)
  keyVaultSecretsUser: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.keyVaultSecretsUser)
  cognitiveServicesOpenAIUser: subscriptionResourceId(
    'Microsoft.Authorization/roleDefinitions',
    roleIds.cognitiveServicesOpenAIUser
  )
  logAnalyticsReader: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleIds.logAnalyticsReader)
  keyVaultSecretsOfficer: subscriptionResourceId(
    'Microsoft.Authorization/roleDefinitions',
    roleIds.keyVaultSecretsOfficer
  )
}

// 対象・マネージドID・ロールから、再デプロイでも変わらない割り当て名を生成
var generatedRoleAssignmentNames = {
  githubDeployFunctionContributor: guid(functionApp.id, oidcPrincipalId, generateRoleIds.websiteContributor)
  functionStorageBlobDataOwner: guid(storageAccount.id, functionPrincipalId, generateRoleIds.storageBlobDataOwner)
  functionKeyVaultSecretsUser: guid(keyVault.id, functionPrincipalId, generateRoleIds.keyVaultSecretsUser)
  functionFoundryOpenAIUser: guid(foundry.id, functionPrincipalId, generateRoleIds.cognitiveServicesOpenAIUser)
  logicAppLogAnalyticsReader: guid(logAnalytics.id, logicAppPrincipalId, generateRoleIds.logAnalyticsReader)
  logicAppKeyVaultSecretsUser: guid(keyVault.id, logicAppPrincipalId, generateRoleIds.keyVaultSecretsUser)
  operatorKeyVaultSecretsOfficer: guid(keyVault.id, operatorPrincipalId, generateRoleIds.keyVaultSecretsOfficer)
}

// ロールの割り当て
resource githubDeployFunctionContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.githubDeployFunctionContributor
  scope: functionApp
  properties: {
    roleDefinitionId: generateRoleIds.websiteContributor
    principalId: oidcPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource functionStorageBlobDataOwner 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.functionStorageBlobDataOwner
  scope: storageAccount
  properties: {
    roleDefinitionId: generateRoleIds.storageBlobDataOwner
    principalId: functionPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource functionKeyVaultSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.functionKeyVaultSecretsUser
  scope: keyVault
  properties: {
    roleDefinitionId: generateRoleIds.keyVaultSecretsUser
    principalId: functionPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource functionFoundryOpenAIUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.functionFoundryOpenAIUser
  scope: foundry
  properties: {
    roleDefinitionId: generateRoleIds.cognitiveServicesOpenAIUser
    principalId: functionPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource logicAppLogAnalyticsReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.logicAppLogAnalyticsReader
  scope: logAnalytics
  properties: {
    roleDefinitionId: generateRoleIds.logAnalyticsReader
    principalId: logicAppPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource logicAppKeyVaultSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.logicAppKeyVaultSecretsUser
  scope: keyVault
  properties: {
    roleDefinitionId: generateRoleIds.keyVaultSecretsUser
    principalId: logicAppPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource operatorKeyVaultSecretsOfficer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: generatedRoleAssignmentNames.operatorKeyVaultSecretsOfficer
  scope: keyVault
  properties: {
    roleDefinitionId: generateRoleIds.keyVaultSecretsOfficer
    principalId: operatorPrincipalId
    principalType: 'User'
  }
}
