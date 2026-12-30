# Express

Express keeps no persistent objects of its own. Every persistent object it queries lives in a
remote catalog, addressed by three-part name unless its database is selected (below). Quote
each segment; the `@` forms are invalid unquoted.

## Selecting it

Express's workgroup is `express-default`, ARN
`arn:aws:redshift-serverless:<region>:<account>:workgroup/express/express-default`. A Data API
call names it with `--database dev`, or names no target and lands there:

```bash
export AWS_SDK_UA_APP_ID="aws#skill#redshift-guide#1.0"
aws redshift-data execute-statement --workgroup-name express-default --database dev --sql "SELECT 1"
```

`--database` also takes an external database, `<producer database>@<RMS catalog>` or
`<bucket>@s3tablescatalog`, and two-part names then resolve inside it. Any other value is
refused at submit. In a session, `USE "<external database>"` does the same while
`current_database()` stays `dev`. `USE "awsdatacatalog"` fails with
`USE awsdatacatalog is not supported.`, so Glue tables keep their three-part name.

Authentication is IAM only: `--db-user` and `--secret-arn` are refused, and
`redshift-serverless:GetCredentials` is checked at `ExecuteStatement`, before any SQL runs.
PostgreSQL clients connect over TLS with `sslmode=verify-full` against the system CA bundle, to
`express-default.express.<region>.redshift-serverless.amazonaws.com:5439` with the user name and
password that `aws redshift-serverless get-credentials --workgroup-name express-default`
returns. Each refusal's message is under *Error to cause*.

## What runs

Anything that creates a persistent object on Express itself, a grant included, is refused the
same way:

```
ERROR: Cannot execute <statement>: Persistent objects are not supported on Amazon Redshift Serverless with Express configuration.
```

The hint reads `Use temporary tables, data sharing writes, or Apache Iceberg writes instead.`
Match on the tail, `not supported on Amazon Redshift Serverless with Express configuration.`,
since the wording before it varies. `CREATE EXTERNAL SCHEMA` is refused too, so the Spectrum
pattern (external schema, then two-part name) does not apply. Temp tables, DML against them,
and session `SET` work.

Remote Iceberg is the write path — no external schema, no `LOCATION`; the catalog determines
placement:

```sql
CREATE TABLE "<bucket>@s3tablescatalog"."<namespace>"."<table>" (id INT, item VARCHAR, amount DOUBLE PRECISION) USING ICEBERG;
INSERT INTO "<bucket>@s3tablescatalog"."<namespace>"."<table>" VALUES (1, 'widget', 29.99);
```

`CREATE EXTERNAL TABLE` is wrong, not an alternative: `STORED AS` takes only PARQUET or
TEXTFILE, yielding a Hive table in a Glue database, not Iceberg in an S3 Tables namespace.
String columns take `VARCHAR`, not `VARCHAR(N)`: a length is refused with the hint
`Use VARCHAR for strings in Iceberg tables.`

An Iceberg `INSERT` inside `BEGIN ... COMMIT` persists, and `ROLLBACK` discards it. Iceberg DDL
inside a transaction is refused, so run it as its own statement:

```
Iceberg DDL is not allowed in multi-statement transaction: create an "iceberg" table
```

A new S3 Tables bucket is readable and writable once its catalog exists; no further
registration.

## COPY and UNLOAD

Both run only with `IAM_ROLE 'SESSION'`, which uses the caller's own IAM permissions on the
bucket. `IAM_ROLE default`, a role ARN, and a missing credentials clause each fail
(*Error to cause*).

```sql
COPY <temp table> FROM 's3://<bucket>/<prefix>/' IAM_ROLE 'SESSION' CSV IGNOREHEADER 1;
UNLOAD ('SELECT ...') TO 's3://<bucket>/<prefix>' IAM_ROLE 'SESSION' ENCRYPTED KMS_KEY_ID '<kms_key_arn>' PARALLEL OFF;
```

`UNLOAD` writes one file per slice, most of them empty for a small result, and `PARALLEL OFF`
writes one file. `ENCRYPTED KMS_KEY_ID` writes the files with SSE-KMS under that key, and the
caller needs `kms:GenerateDataKey` on it; without the clause they take the bucket's default
encryption.

## Naming, one form per class

| Class | Form |
|---|---|
| Glue Data Catalog over S3 | `"awsdatacatalog"."<glue database>"."<table>"` |
| Redshift datashare or warehouse namespace (RMS) | `"<producer database>@<RMS catalog>"."<schema>"."<table>"` |
| Iceberg in S3 Tables | `"<bucket>@s3tablescatalog"."<namespace>"."<table>"` |

Only the Glue form has no `@`: its first segment is the catalog.

## Discovery

```sql
SHOW CATALOGS;
SHOW DATABASES FROM CATALOG "<catalog>";
SHOW SCHEMAS FROM DATABASE "awsdatacatalog";          -- Glue
SHOW SCHEMAS FROM DATABASE "<db>@<catalog>";          -- RMS, S3 Tables
SHOW TABLES FROM SCHEMA "<db>@<catalog>"."<schema>";
```

`SHOW SCHEMAS` addresses a database, `SHOW DATABASES FROM CATALOG` a catalog, so a bare catalog
name is not a valid `SHOW SCHEMAS` argument. Child databases return suffixed `@<parent>`, the
first segment of the three-part name.

Only `SHOW DATABASES` omits without erroring: without the Glue permission it returns
`awsdatacatalog` plus the local database. `SHOW CATALOGS` and
`SHOW SCHEMAS FROM DATABASE` name the action they lack. `SHOW TABLE` and `SHOW EXTERNAL TABLE`
answer for S3 Tables only; on a Glue or RMS table they report
`ERROR: Could not find external table <schema>.<table>` for a table `SHOW TABLES` lists and
`SELECT` reads.

## Permissions

Base for any statement: `redshift-data:ExecuteStatement`, `DescribeStatement`,
`GetStatementResult`, plus `redshift-serverless:GetCredentials`.

| Doing | Add |
|---|---|
| `SHOW CATALOGS` | `glue:GetCatalogs` |
| `SHOW DATABASES FROM CATALOG`, `SHOW SCHEMAS` | `glue:GetDatabases` |
| `SHOW TABLES`, `SHOW COLUMNS` | `glue:GetTables` |
| Read a Glue-over-S3 table | `glue:GetTable`, `s3:GetObject`, plus `s3:ListBucket` when files are resolved by prefix listing |
| Read S3 Tables or a Lake Formation-registered location | `glue:GetTable`, `lakeformation:GetDataAccess`, no `s3:*` |
| Read an RMS datashare | `glue:GetTable` and producer-side grants — no `s3:*`, no Lake Formation |

Access control is per catalog. IAM mode vends data with no Lake Formation grant. Lake Formation
mode needs `SELECT` and `DESCRIBE` on the resource — `DESCRIBE` alone is refused — and the
table's creator needs neither.

RMS: the producer grants to the consumer's database user `"IAMR:<role name>"` —
`GRANT USAGE ON SCHEMA` and `GRANT SELECT ON <table>`. Recreating the table drops both.

## Error to cause

| Message | Cause |
|---|---|
| `AccessDeniedException: Not authorized for ExpressConfiguration APIs.` from `GetCredentials`, `Express workgroup is currently not supported` from `ExecuteStatement` | Express is not activated in this account and Region; it is activated once per account and Region |
| `is not authorized to perform: redshift-serverless:GetCredentials` | base IAM missing; no SQL ran |
| `ValidationException: Invalid database: Express only supports 'dev' or an external database` | `--database` names neither `dev` nor an external database |
| `ValidationException: DB User cannot be set during a serverless request.` | `--db-user` passed |
| `ValidationException: SecretArn is not supported for Express requests.` | `--secret-arn` passed |
| `Cannot find default IAM role on this cluster` | `COPY` or `UNLOAD` with `IAM_ROLE default` |
| `User <database user ARN> is not authorized to assume IAM Role <arn>.` | `COPY` or `UNLOAD` with a role ARN |
| `invalid CREDENTIALS clause` | `COPY` or `UNLOAD` with no credentials clause |
| `S3ServiceException:User: … is not authorized to perform: kms:GenerateDataKey on resource: <key ARN>` | `UNLOAD … ENCRYPTED KMS_KEY_ID` without `kms:GenerateDataKey` on that key for the caller |
| `AwsClientException: EntityNotFoundException from glue - Database <name> not found.` | catalog or database name wrong |
| `AwsClientException: AccessDeniedException from glue - User: … is not authorized to perform: glue:GetTable` | IAM missing that Glue action |
| `AwsClientException: AccessDeniedException from glue - Insufficient Lake Formation permission(s) on <table>` | IAM is fine; the Lake Formation grant is missing |
| `Access denied when calling federation source: Unable to retrieve credentials from Lake Formation` | `lakeformation:GetDataAccess` or the location registration is missing |

Glue errors surface verbatim: an `EntityNotFoundException` here is Glue's text, not a Redshift
relation error.
