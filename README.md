# AWS Rescue

**Reto 5: Productividad laboral**

AWS Rescue es un copiloto inteligente que diagnostica y soluciona errores de
desarrollo y de AWS. Pegas un log de error, eliges el entorno (Docker, IAM, EC2,
CDK/Lambda, Linux) y un ingeniero SRE asistido por IA te devuelve, en segundos y
en español sencillo, qué pasó y cómo arreglarlo.

El objetivo es **productividad laboral**: reduce el tiempo que un desarrollador o
equipo de operaciones pierde buscando en la documentación, foros y páginas de
error. En lugar de interrumpir el trabajo para investigar, obtiene de inmediato
una clasificación del error, la causa probable, los pasos de solución, un comando
para verificar y el enlace a la documentación oficial.

Todo el backend es serverless en **us-east-2** y usa Amazon Bedrock (Nova Lite)
para el razonamiento. El frontend es un sitio estático servido desde S3.

## Arquitectura

```
                           ┌──────────────────────────┐
                           │   Navegador (frontend)    │
                           │  sitio estático en S3     │
                           └────────────┬─────────────┘
                                        │ HTTPS (fetch)
                                        ▼
                        ┌───────────────────────────────┐
                        │  API Gateway — HTTP API         │
                        │  CORS *                         │
                        │   POST /diagnose  GET /history  │
                        └───────────────┬─────────────────┘
                                        │
                                        ▼
                    ┌───────────────────────────────────────┐
                    │  AWS Lambda (Python 3.12, arm64)        │
                    │  256 MB · timeout 30 s                  │
                    └───────┬───────────────────────┬─────────┘
                            │                        │
          invoca el modelo  ▼                        ▼  lee / escribe
            ┌───────────────────────────┐   ┌───────────────────────────┐
            │  Amazon Bedrock            │   │  DynamoDB                  │
            │  amazon.nova-lite-v1:0     │   │  AwsRescueHistory          │
            │  (razonamiento SRE)        │   │  (histórico de diagnósticos)│
            └───────────────────────────┘   └───────────────────────────┘
```

Flujo: el frontend en **S3** llama al **API Gateway**, que invoca la **Lambda en
Python 3.12**. La Lambda consulta a **Amazon Bedrock Nova Lite** como ingeniero
SRE, guarda el resultado en **DynamoDB** y lo devuelve. Si Bedrock se ve limitado
por cuota o throttling, la Lambda entrega un diagnóstico de respaldo bien
estructurado para que el endpoint **nunca falle**.

## Las 5 capacidades SRE

Cada diagnóstico devuelve exactamente estos cinco campos, pensados como el flujo
que seguiría un ingeniero de confiabilidad al atender un incidente:

1. **Clasificación del error** (`categoria`) — a qué dominio pertenece el fallo:
   red, base de datos, permisos IAM, configuración, recursos/capacidad, etc. Sitúa
   el problema de un vistazo.
2. **Causa probable en español sencillo** (`causa_probable`) — la causa raíz más
   probable explicada en una frase clara, sin jerga innecesaria.
3. **Solución paso a paso** (`solucion_pasos`) — una lista ordenada de acciones
   concretas para resolver el problema.
4. **Comando de verificación** (`comando_verificacion`) — un comando CLI/shell
   listo para copiar que confirma el diagnóstico o valida la corrección.
5. **Enlace a documentación oficial** (`documentacion_url`) — la referencia de AWS
   u oficial relevante para profundizar.

## Demo público

- **Aplicación web:** la URL del sitio se publica como output `WebsiteURL` al
  ejecutar `cdk deploy` (sitio estático en S3). Ábrela en el navegador y empieza a
  diagnosticar.
- **API:** `https://bo2fnk0x92.execute-api.us-east-2.amazonaws.com`
  (rutas `POST /diagnose` y `GET /history`).

> Sustituye la URL del API por la de tu propio despliegue si usas otra cuenta o
> región; el frontend la toma de la constante `API_URL` en `frontend/index.html`.

## Recursos desplegados

| Recurso       | Detalle                                                               |
| ------------- | --------------------------------------------------------------------- |
| S3            | Bucket con Static Website Hosting (público) + despliegue de `frontend` |
| API Gateway   | HTTP API, CORS `*`, rutas `POST /diagnose` y `GET /history`           |
| Lambda        | Python 3.12, arm64, 256 MB, timeout 30 s                             |
| Amazon Bedrock| Modelo `amazon.nova-lite-v1:0` (razonamiento SRE)                    |
| DynamoDB      | `AwsRescueHistory`, PAY_PER_REQUEST, PK `id` (string), `RETAIN`       |
| IAM           | `bedrock:InvokeModel` sobre Nova Lite + lectura/escritura en la tabla |

## Endpoints

### `POST /diagnose`

Request:

```json
{ "error_log": "...", "context": "..." }
```

Response (`200`):

```json
{
  "id": "uuid",
  "created_at": "2025-01-01T00:00:00+00:00",
  "source": "bedrock",
  "diagnostico": {
    "categoria": "...",
    "causa_probable": "...",
    "solucion_pasos": ["...", "..."],
    "comando_verificacion": "...",
    "documentacion_url": "https://docs.aws.amazon.com/..."
  }
}
```

Si Bedrock responde con throttling o cuota excedida, el endpoint **nunca falla**:
devuelve un diagnóstico de respaldo bien estructurado con `"source": "fallback"`.

### `GET /history`

Devuelve los últimos 5 diagnósticos:

```json
{ "count": 5, "items": [ { "id": "...", "created_at": "...", "diagnostico": { ... } } ] }
```

## Requisitos previos

- Node.js 20+ y npm
- Credenciales AWS con permiso para desplegar en `us-east-2`
- Acceso al modelo **Nova Lite** habilitado en Amazon Bedrock (consola de Bedrock →
  *Model access*) en `us-east-2`
- CDK Toolkit bootstrapeado en la cuenta/región (ver paso 2)

## Despliegue con CDK

```bash
# 1. Instala dependencias
npm install

# 2. Bootstrap de la cuenta/región (solo la primera vez)
npx cdk bootstrap aws://<ACCOUNT_ID>/us-east-2

# 3. (Opcional) Verifica tipos, tests y plantilla antes de desplegar
npm run build        # chequeo de tipos TypeScript
npm test             # tests de infraestructura (jest + assertions)
npm run synth        # genera la plantilla CloudFormation
npm run diff         # diferencias contra lo ya desplegado

# 4. Despliega el stack completo (backend + sitio en S3)
npm run deploy       # equivale a: npx cdk deploy
```

Al terminar, `cdk deploy` imprime los outputs:

- **`WebsiteURL`** — URL pública del sitio estático (ábrela en el navegador).
- **`ApiUrl`** — URL base del HTTP API.
- **`TableName`** — tabla DynamoDB del histórico.

El `BucketDeployment` sube `frontend/index.html` al bucket S3 en cada despliegue,
así que publicar cambios del frontend es simplemente volver a ejecutar
`npm run deploy`.

### Prueba rápida tras desplegar

```bash
API=<ApiUrl del output>

curl -s -X POST "$API/diagnose" \
  -H 'Content-Type: application/json' \
  -d '{"error_log":"ProvisionedThroughputExceededException on table Orders","context":"Picos de tráfico en checkout"}' | jq

curl -s "$API/history" | jq
```

### Limpieza

```bash
npx cdk destroy
```

> La tabla `AwsRescueHistory` tiene `RemovalPolicy.RETAIN`: no se elimina con
> `cdk destroy` para no perder el histórico. Bórrala a mano si ya no la necesitas.

## Estructura del proyecto

```
.
├── bin/aws-rescue.ts          # entrypoint CDK (región us-east-2)
├── lib/aws-rescue-stack.ts    # S3 + API Gateway + Lambda + Bedrock + DynamoDB
├── lambda/handler.py          # lógica Bedrock + DynamoDB + diagnóstico de respaldo
├── frontend/index.html        # sitio estático (consola SRE, autocontenido)
├── test/aws-rescue.test.ts    # assertions sobre la plantilla sintetizada
├── cdk.json · tsconfig.json · jest.config.js · package.json
```
