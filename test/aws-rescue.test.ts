import * as cdk from 'aws-cdk-lib';
import { Template, Match } from 'aws-cdk-lib/assertions';
import { AwsRescueStack } from '../lib/aws-rescue-stack';

function synth(): Template {
  const app = new cdk.App();
  const stack = new AwsRescueStack(app, 'TestStack', {
    env: { account: '123456789012', region: 'us-east-2' },
  });
  return Template.fromStack(stack);
}

describe('AwsRescueStack', () => {
  const template = synth();

  test('DynamoDB table AwsRescueHistory is on-demand with id partition key', () => {
    template.hasResourceProperties('AWS::DynamoDB::GlobalTable', {
      TableName: 'AwsRescueHistory',
      BillingMode: 'PAY_PER_REQUEST',
      AttributeDefinitions: Match.arrayWith([
        { AttributeName: 'id', AttributeType: 'S' },
      ]),
      KeySchema: Match.arrayWith([{ AttributeName: 'id', KeyType: 'HASH' }]),
    });
  });

  test('Lambda is Python 3.12, arm64, 256MB, 30s timeout', () => {
    template.hasResourceProperties('AWS::Lambda::Function', {
      Runtime: 'python3.12',
      Architectures: ['arm64'],
      MemorySize: 256,
      Timeout: 30,
      Handler: 'handler.handler',
    });
  });

  test('Lambda role can invoke the Nova Lite Bedrock model', () => {
    template.hasResourceProperties('AWS::IAM::Policy', {
      PolicyDocument: {
        Statement: Match.arrayWith([
          Match.objectLike({
            Action: 'bedrock:InvokeModel',
            Effect: 'Allow',
            Resource: 'arn:aws:bedrock:us-east-2::foundation-model/amazon.nova-lite-v1:0',
          }),
        ]),
      },
    });
  });

  test('HTTP API exists with POST /diagnose and GET /history routes', () => {
    template.resourceCountIs('AWS::ApiGatewayV2::Api', 1);
    template.hasResourceProperties('AWS::ApiGatewayV2::Route', {
      RouteKey: 'POST /diagnose',
    });
    template.hasResourceProperties('AWS::ApiGatewayV2::Route', {
      RouteKey: 'GET /history',
    });
  });

  test('HTTP API has CORS allowing all origins', () => {
    template.hasResourceProperties('AWS::ApiGatewayV2::Api', {
      CorsConfiguration: Match.objectLike({
        AllowOrigins: ['*'],
      }),
    });
  });

  test('S3 bucket is configured for public static website hosting', () => {
    template.hasResourceProperties('AWS::S3::Bucket', {
      WebsiteConfiguration: {
        IndexDocument: 'index.html',
        ErrorDocument: 'index.html',
      },
    });
    // The frontend is deployed via a BucketDeployment custom resource.
    template.resourceCountIs('Custom::CDKBucketDeployment', 1);
  });

  test('Stack exports the WebsiteURL output', () => {
    template.hasOutput('WebsiteURL', {});
  });
});
