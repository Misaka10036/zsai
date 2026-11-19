import { z } from 'zod';

export const ProductionDataSchema = z
  .object({
    source_type: z.enum(['snapshot', 'postgresql']),
    connector_id: z.string().min(1),
    path: z.string(),
    default_repo_id: z.string().optional(),
    filename_regex: z.string(),
    postgres_schema: z.string(),
    postgres_batch_size: z.number().optional(),
    query_timeout: z.number().optional(),
    week_mode: z.string(),
    timezone: z.string().min(1),
    sample_limit: z.number().int().positive(),
    skip_if_missing: z.boolean().optional(),
  })
  .superRefine((value, context) => {
    const required =
      value.source_type === 'snapshot'
        ? (['path', 'filename_regex'] as const)
        : (['postgres_schema'] as const);
    for (const name of required) {
      if (!value[name].trim()) {
        context.addIssue({
          code: z.ZodIssueCode.too_small,
          type: 'string',
          minimum: 1,
          inclusive: true,
          path: [name],
          message: 'Required',
        });
      }
    }
    if (value.source_type === 'postgresql') {
      for (const [name, maximum] of [
        ['postgres_batch_size', 10000],
        ['query_timeout', 3600],
      ] as const) {
        const number = value[name];
        if (
          number === undefined ||
          !Number.isInteger(number) ||
          number < 1 ||
          number > maximum
        ) {
          context.addIssue({
            code: z.ZodIssueCode.custom,
            path: [name],
            message: `1-${maximum}`,
          });
        }
      }
    }
  });

export type ProductionDataFormValues = z.infer<typeof ProductionDataSchema>;
