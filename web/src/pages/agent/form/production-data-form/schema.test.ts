import { ProductionDataSchema } from './schema';

const Values = {
  source_type: 'snapshot',
  connector_id: 'source',
  path: '/数据库镜像',
  filename_regex: '.*\\.sql(?:\\.gz)?$',
  postgres_schema: 'public',
  postgres_batch_size: 2000,
  query_timeout: 120,
  week_mode: 'this_week',
  timezone: 'Asia/Shanghai',
  sample_limit: 8,
  skip_if_missing: false,
};

it('validates snapshot locations without requiring database options', () => {
  expect(
    ProductionDataSchema.safeParse({
      ...Values,
      postgres_schema: '',
      postgres_batch_size: undefined,
      query_timeout: undefined,
    }).success,
  ).toBe(true);
  expect(
    ProductionDataSchema.safeParse({ ...Values, filename_regex: '' }).success,
  ).toBe(false);
});

it('requires a PostgreSQL schema and bounded reads without snapshot fields', () => {
  const direct = {
    ...Values,
    source_type: 'postgresql',
    path: '',
    filename_regex: '',
  };
  expect(ProductionDataSchema.safeParse(direct).success).toBe(true);
  expect(
    ProductionDataSchema.safeParse({ ...direct, postgres_schema: ' ' }).success,
  ).toBe(false);
  expect(
    ProductionDataSchema.safeParse({ ...direct, postgres_batch_size: 10001 })
      .success,
  ).toBe(false);
  expect(
    ProductionDataSchema.safeParse({ ...direct, query_timeout: 0 }).success,
  ).toBe(false);
  expect(
    ProductionDataSchema.safeParse({ ...direct, connector_id: '' }).success,
  ).toBe(false);
});
