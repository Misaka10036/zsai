import { FormContainer } from '@/components/form-container';
import NumberInput from '@/components/originui/number-input';
import { SelectWithSearch } from '@/components/originui/select-with-search';
import { RAGFlowFormItem } from '@/components/ragflow-form';
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import {
  SeafileDirectoryTree,
  SeafileLibrarySelect,
} from '@/pages/user-setting/data-source/component/seafile-browser';
import { FormTooltip } from '@/components/ui/tooltip';
import { DataSourceKey } from '@/pages/user-setting/data-source/constant';
import { useListDataSource } from '@/pages/user-setting/data-source/hooks';
import { zodResolver } from '@hookform/resolvers/zod';
import { memo, useCallback, useMemo } from 'react';
import { useForm, useWatch } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { initialProductionDataValues } from '../../constant';
import { useFormValues } from '../../hooks/use-form-values';
import { useWatchFormChange } from '../../hooks/use-watch-form-change';
import { INextOperatorForm } from '../../interface';
import { FormWrapper } from '../components/form-wrapper';
import { ProductionDataSchema, type ProductionDataFormValues } from './schema';

function Label({ label, tip }: { label: string; tip: string }) {
  return (
    <FormLabel className="flex items-center gap-1">
      {label}
      <FormTooltip tooltip={tip} />
    </FormLabel>
  );
}

function ProductionDataForm({ node }: INextOperatorForm) {
  const { t } = useTranslation();
  const { list, isFetching } = useListDataSource();
  const defaults = useFormValues(initialProductionDataValues, node);
  const form = useForm<ProductionDataFormValues>({
    defaultValues: { ...initialProductionDataValues, ...defaults },
    resolver: zodResolver(ProductionDataSchema),
    mode: 'onChange',
  });
  useWatchFormChange(node?.id, form);
  const repoId = useWatch({ control: form.control, name: 'default_repo_id' });
  const sourceType = useWatch({ control: form.control, name: 'source_type' });
  const isPostgres = sourceType === 'postgresql';
  const options = useMemo(
    () =>
      (list || [])
        .filter(
          (item) =>
            item.source ===
            (isPostgres ? DataSourceKey.POSTGRESQL : DataSourceKey.SEAFILE),
        )
        .map((item) => ({ value: item.id, label: item.name || item.id })),
    [list, isPostgres],
  );
  const inheritsWeek = Boolean(defaults.daily_data);

  const handleSourceTypeChange = useCallback(
    (value: string) => {
      if (value !== 'snapshot' && value !== 'postgresql') return;
      form.setValue('source_type', value, {
        shouldDirty: true,
        shouldValidate: true,
      });
      form.setValue('connector_id', '', { shouldDirty: true });
      form.setValue('default_repo_id', '', { shouldDirty: true });
    },
    [form],
  );

  const handleRepoChange = useCallback(
    (value?: string) => {
      const previous = form.getValues('default_repo_id') || '';
      form.setValue('default_repo_id', value || '', { shouldDirty: true });
      if (value !== previous) {
        form.setValue('path', '/', { shouldDirty: true, shouldValidate: true });
      }
    },
    [form],
  );

  return (
    <Form {...form}>
      <FormWrapper>
        <FormContainer>
          <FormField
            control={form.control}
            name="source_type"
            render={({ field }) => (
              <FormItem>
                <Label
                  label={t('flow.productionDataSourceType')}
                  tip={t('flow.productionDataSourceTypeTip')}
                />
                <FormControl>
                  <SelectWithSearch
                    {...field}
                    onChange={handleSourceTypeChange}
                    options={[
                      {
                        value: 'snapshot',
                        label: t('flow.productionDataSnapshot'),
                      },
                      {
                        value: 'postgresql',
                        label: t('flow.productionDataPostgres'),
                      },
                    ]}
                    allowClear={false}
                  />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          <FormField
            control={form.control}
            name="connector_id"
            render={({ field }) => (
              <FormItem>
                <Label
                  label={t(
                    isPostgres
                      ? 'flow.productionDataPostgresConnector'
                      : 'flow.productionDataConnector',
                  )}
                  tip={t(
                    isPostgres
                      ? 'flow.productionDataPostgresConnectorTip'
                      : 'flow.productionDataConnectorTip',
                  )}
                />
                <FormControl>
                  <SelectWithSearch
                    {...field}
                    options={options}
                    placeholder={
                      isFetching
                        ? t('flow.seafileConnectorLoading')
                        : t('flow.productionDataConnectorPlaceholder')
                    }
                    allowClear={false}
                  />
                </FormControl>
                <FormMessage />
              </FormItem>
            )}
          />
          {isPostgres ? (
            <>
              <RAGFlowFormItem
                name="postgres_schema"
                label={t('flow.productionDataPostgresSchema')}
                tooltip={t('flow.productionDataPostgresSchemaTip')}
              >
                <Input />
              </RAGFlowFormItem>
              <RAGFlowFormItem
                name="postgres_batch_size"
                label={t('flow.productionDataBatchSize')}
                tooltip={t('flow.productionDataBatchSizeTip')}
              >
                <NumberInput className="w-full" />
              </RAGFlowFormItem>
              <RAGFlowFormItem
                name="query_timeout"
                label={t('flow.productionDataQueryTimeout')}
                tooltip={t('flow.productionDataQueryTimeoutTip')}
              >
                <NumberInput className="w-full" />
              </RAGFlowFormItem>
            </>
          ) : (
            <>
              <FormField
                control={form.control}
                name="default_repo_id"
                render={({ field }) => (
                  <FormItem>
                    <Label
                      label={t('flow.productionDataRepo')}
                      tip={t('flow.productionDataRepoTip')}
                    />
                    <FormControl>
                      <SeafileLibrarySelect
                        connectorId={connectorId}
                        value={field.value}
                        allowClear
                        onChange={handleRepoChange}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <FormField
                control={form.control}
                name="path"
                render={({ field }) => (
                  <FormItem>
                    <Label
                      label={t('flow.productionDataPath')}
                      tip={t('flow.productionDataPathTip')}
                    />
                    <FormControl>
                      <SeafileDirectoryTree
                        connectorId={connectorId}
                        repoId={repoId}
                        value={field.value}
                        onChange={field.onChange}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <RAGFlowFormItem
                name="filename_regex"
                label={t('flow.productionDataFilename')}
                tooltip={t('flow.productionDataFilenameTip')}
              >
                <Input />
              </RAGFlowFormItem>
            </>
          )}
          {inheritsWeek ? (
            <p className="text-sm text-muted-foreground">
              {t('flow.productionDataInheritsWeek')}
            </p>
          ) : (
            <>
              <FormField
                control={form.control}
                name="week_mode"
                render={({ field }) => (
                  <FormItem>
                    <Label
                      label={t('flow.seafileWeekMode')}
                      tip={t('flow.seafileWeekModeTip')}
                    />
                    <FormControl>
                      <SelectWithSearch
                        {...field}
                        options={[
                          {
                            value: 'this_week',
                            label: t('flow.seafileWeekModeThisWeek'),
                          },
                          {
                            value: 'last_complete_week',
                            label: t('flow.seafileWeekModeLastWeek'),
                          },
                        ]}
                        allowClear={false}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <RAGFlowFormItem
                name="timezone"
                label={t('flow.seafileTimezone')}
                tooltip={t('flow.seafileTimezoneTip')}
              >
                <Input />
              </RAGFlowFormItem>
            </>
          )}
          <RAGFlowFormItem
            name="sample_limit"
            label={t('flow.productionDataSampleLimit')}
            tooltip={t('flow.productionDataSampleLimitTip')}
          >
            <NumberInput className="w-full" />
          </RAGFlowFormItem>
          {!isPostgres && !inheritsWeek && (
            <FormField
              control={form.control}
              name="skip_if_missing"
              render={({ field }) => (
                <FormItem>
                  <Label
                    label={t('flow.productionDataSkipIfMissing')}
                    tip={t('flow.productionDataSkipIfMissingTip')}
                  />
                  <FormControl>
                    <Switch
                      checked={!!field.value}
                      onCheckedChange={field.onChange}
                    />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />
          )}
        </FormContainer>
      </FormWrapper>
    </Form>
  );
}

export default memo(ProductionDataForm);
