param env string
param region string
param location string

param workspaceId string
param appInsightsName string
param vaultUri string

@description('配信時刻。日本時間の時を0〜23で指定する。例：[8, 20]')
param deliveryHoursJst array

@description('配信予定時刻から監視を実行するまでの猶予時間（分）。')
@minValue(0)
@maxValue(59)
param monitoringDelayMinutes int = 45

resource la 'Microsoft.Logic/workflows@2019-05-01' = {
  name: 'logic-azurenews-${env}-${region}'
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    state: 'Enabled'
    definition: loadJsonContent('definition.json').definition
    parameters: {
      workspaceId: {
        value: workspaceId
      }
      appInsightsName: {
        value: appInsightsName
      }
      vaultUri: {
        value: vaultUri
      }

      // 配信予定時刻と、監視までの猶予時間
      deliveryHoursJst: {
        value: deliveryHoursJst
      }
      monitoringDelayMinutes: {
        value: monitoringDelayMinutes
      }
    }
  }
}

output principalId string = la.identity.principalId
