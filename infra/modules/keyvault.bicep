param env string
param region string
param location string

resource kv 'Microsoft.KeyVault/vaults@2026-05-15' = {
  name: 'kv-azurenews-${env}-${region}'
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enableRbacAuthorization: true
    publicNetworkAccess: 'Enabled'
  }
}

// シークレットの値はデプロイ後に安全な方法で登録する。
output vaultUri string = kv.properties.vaultUri
output vaultName string = kv.name
