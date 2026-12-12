targetScope = 'resourceGroup'

param env string
param region string
param location string

param githubAccount string
param githubRepositoryId string
param useGeneratedSuffix bool = false

// グローバルで名前が重複しにくいよう、Key VaultとStorageの名前にリソースグループIDのハッシュの先頭4文字を使う。
var globalNameSuffix = useGeneratedSuffix ? take(uniqueString(resourceGroup().id), 4) : region

// Keyvault
module keyvault 'modules/keyvault.bicep' = {
  params: {
    env: env
    nameSuffix: globalNameSuffix
    location: location
  }
}

// Storage Account
module storageAccount 'modules/storageAccount.bicep' = {
  params: {
    env: env
    nameSuffix: globalNameSuffix
    location: location
  }
}

// AI Foundry
module foundry 'modules/foundry.bicep' = {
  params: {
    env: env
    region: region
    location: location
  }
}

// GitHub ActionsのOIDC認証
module oidc 'modules/oidc.bicep' = {
  params: {
    env: env
    region: region
    location: location
    githubAccount: githubAccount
    githubRepositoryId: githubRepositoryId
  }
}

// Azure Monitor
module monitor 'modules/monitor.bicep' = {
  params: {
    env: env
    region: region
    location: location
  }
}

// Function 
module function 'modules/function.bicep' = {
  params: {
    env: env
    region: region
    location: location
    blobEndpoint: storageAccount.outputs.blobEndpoint
    foundryEndpoint: foundry.outputs.foundryEndpoint
    appInsightsConnectionString: monitor.outputs.appInsightsConnectionString
    vaultUri: keyvault.outputs.vaultUri
  }
}

// Logic App
var appSettings = loadJsonContent('../app/settings.json')

module logicApp 'modules/logicApp/logicApp.bicep' = {
  params: {
    env: env
    region: region
    location: location
    workspaceId: monitor.outputs.workspaceId
    appInsightsName: monitor.outputs.appInsightsName
    vaultUri: keyvault.outputs.vaultUri

    deliveryHoursJst: appSettings.delivery.hours_jst
  }
}

// ロール定義と権限割り当て
var roleIds = {
  websiteContributor: 'de139f84-1756-47ae-9be6-808fbbe84772'
  storageBlobDataOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  keyVaultSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  cognitiveServicesOpenAIUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
  logAnalyticsReader: '73c42c96-874c-492b-b04d-ab87d138a893'
}

module rbac 'modules/rbac.bicep' = {
  params: {
    // 権限を付与する対象リソース
    functionName: function.outputs.functionName
    storageAccountName: storageAccount.outputs.storageAccountName
    keyVaultName: keyvault.outputs.vaultName
    foundryName: foundry.outputs.foundryName
    logAnalyticsName: monitor.outputs.logAnalyticsName

    // 権限を受けるマネージドID
    functionPrincipalId: function.outputs.principalId
    logicAppPrincipalId: logicApp.outputs.principalId
    oidcPrincipalId: oidc.outputs.principalId

    // シークレットの管理権限を付与する操作ユーザーのオブジェクトID
    operatorPrincipalId: deployer().objectId

    roleIds: roleIds
  }
}
