#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { AwsRescueStack } from '../lib/aws-rescue-stack';

const app = new cdk.App();

new AwsRescueStack(app, 'AwsRescueStack', {
  // AWS Rescue runs in us-east-2 as required.
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: 'us-east-2',
  },
  description: 'AWS Rescue backend: DynamoDB history, Bedrock-backed diagnose Lambda, and HTTP API.',
});

app.synth();
