import * as path from 'path';
import {
  Stack,
  StackProps,
  Duration,
  RemovalPolicy,
  CfnOutput,
} from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import { HttpApi, CorsHttpMethod, HttpMethod } from 'aws-cdk-lib/aws-apigatewayv2';
import { HttpLambdaIntegration } from 'aws-cdk-lib/aws-apigatewayv2-integrations';

/**
 * AWS Rescue backend stack.
 *
 * Provisions:
 *  - DynamoDB table `AwsRescueHistory` for stored diagnoses.
 *  - A Python 3.12 arm64 Lambda that calls Amazon Bedrock (Nova Lite) and
 *    reads/writes the table.
 *  - An HTTP API (CORS *) exposing POST /diagnose and GET /history.
 *  - A public S3 static website hosting the ./frontend site, deployed
 *    automatically via BucketDeployment.
 */
export class AwsRescueStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);

    // The Bedrock model used for diagnosis.
    const bedrockModelId = 'amazon.nova-lite-v1:0';

    // --- DynamoDB: diagnosis history -------------------------------------
    const historyTable = new dynamodb.TableV2(this, 'HistoryTable', {
      tableName: 'AwsRescueHistory',
      partitionKey: { name: 'id', type: dynamodb.AttributeType.STRING },
      billing: dynamodb.Billing.onDemand(),
      // Keep the history across stack updates; this is stateful data.
      removalPolicy: RemovalPolicy.RETAIN,
    });

    // Own the log group explicitly (one month retention) instead of the
    // deprecated `logRetention` prop, which provisions a custom resource.
    const logGroup = new logs.LogGroup(this, 'DiagnoseFunctionLogs', {
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    // --- Lambda: diagnose + history --------------------------------------
    const diagnoseFn = new lambda.Function(this, 'DiagnoseFunction', {
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.ARM_64,
      handler: 'handler.handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', 'lambda')),
      memorySize: 256,
      timeout: Duration.seconds(30),
      logGroup,
      environment: {
        TABLE_NAME: historyTable.tableName,
        BEDROCK_MODEL_ID: bedrockModelId,
        // boto3 retries are handled explicitly in the handler; keep SDK quiet.
        AWS_RETRY_MODE: 'standard',
      },
    });

    // DynamoDB read/write access via grant (least privilege on this table).
    historyTable.grantReadWriteData(diagnoseFn);

    // Permission to invoke the specific Bedrock model in this region.
    diagnoseFn.addToRolePolicy(
      new iam.PolicyStatement({
        sid: 'InvokeBedrockNovaLite',
        effect: iam.Effect.ALLOW,
        actions: ['bedrock:InvokeModel'],
        resources: [
          // Foundation model ARN is region-scoped and account-agnostic.
          `arn:aws:bedrock:${this.region}::foundation-model/${bedrockModelId}`,
        ],
      }),
    );

    // --- HTTP API --------------------------------------------------------
    const integration = new HttpLambdaIntegration('DiagnoseIntegration', diagnoseFn);

    const httpApi = new HttpApi(this, 'HttpApi', {
      apiName: 'aws-rescue-api',
      description: 'AWS Rescue HTTP API',
      corsPreflight: {
        allowOrigins: ['*'],
        allowMethods: [CorsHttpMethod.GET, CorsHttpMethod.POST, CorsHttpMethod.OPTIONS],
        allowHeaders: ['content-type', 'authorization'],
      },
    });

    httpApi.addRoutes({
      path: '/diagnose',
      methods: [HttpMethod.POST],
      integration,
    });

    httpApi.addRoutes({
      path: '/history',
      methods: [HttpMethod.GET],
      integration,
    });

    // --- S3 static website (public) --------------------------------------
    // NOTE: this bucket is INTENTIONALLY public — it serves a static site
    // via S3 Website Hosting. Public access is required for anonymous reads,
    // so Block Public Access is disabled and a public-read policy is attached.
    const siteBucket = new s3.Bucket(this, 'SiteBucket', {
      websiteIndexDocument: 'index.html',
      websiteErrorDocument: 'index.html',
      // Required for a public static website.
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ACLS_ONLY,
      publicReadAccess: true,
      // Dev convenience: tear the site down cleanly with the stack.
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    // Upload the contents of ./frontend to the bucket on every deploy.
    new s3deploy.BucketDeployment(this, 'DeployFrontend', {
      sources: [s3deploy.Source.asset(path.join(__dirname, '..', 'frontend'))],
      destinationBucket: siteBucket,
    });

    // --- Outputs ---------------------------------------------------------
    new CfnOutput(this, 'ApiUrl', {
      value: httpApi.apiEndpoint,
      description: 'Base URL of the AWS Rescue HTTP API',
    });
    new CfnOutput(this, 'TableName', {
      value: historyTable.tableName,
      description: 'DynamoDB history table',
    });
    new CfnOutput(this, 'WebsiteURL', {
      value: siteBucket.bucketWebsiteUrl,
      description: 'Public URL of the AWS Rescue static website',
    });
  }
}
