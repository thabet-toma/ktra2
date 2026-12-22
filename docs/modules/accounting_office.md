# accounting_office — موديول مكتب المحاسبة: زبون المكتب وبطاقته وجهاته وإعداداته وأدواره وخدماته وباقاته والتزاماته وشغلاته وتنبيهاته ودفترِ زبونه

## الغرض
المكتب شركة بقالب `accounting_office` ولها زبائن (منشآت بملف ضريبي واحد ليست `Partner` ولا شركة) وبطاقات وجهات وإعدادات وأدوار وخدمات وباقات ومواعيد والتزامات وتنبيهات وأوراق وتذكيرات وأتعاب ودفعات ودفتر زبون.
نقاطه تحت `/api/accounting-office/` خلف ترخيص الوحدة (404 لغير المرخصة) وصلاحيات `core/access.py`؛ والعزل في كل استعلام والرؤية `visible_clients` والمبالغ بقناع `office.amounts.view`.
المال عبر `accounting.services.post_journal` إلا دفتر الزبون — استثناء موثق في `docs/decisions/client_books.md` يحرسه مسح `ast`.
التاريخ الكامل في `docs/history/modules/accounting_office.md` والـAPI المولد في `docs/API_INDEX.md`.

## أهم الملفات
- `accounting_office/models.py` — النماذج الستون والاختيارات وحارس العضوية.
- `accounting_office/settings_registry.py` — سجل الإعدادات والاختيارات والأقفال.
- `accounting_office/services/` — منطق المكتب موزّعاً على وحدات:
  - `accounting_office/services/__init__.py` — إعادة تصدير كل الأسماء.
  - `accounting_office/services/foundation.py` — الأساس: الثوابت والرؤية والقناع والمداخل المؤجّلة.
  - `accounting_office/services/office_settings.py` — المحلّل والإعدادات وحرّاسها.
  - `accounting_office/services/alerts.py` — التنبيهات الداخلية وتوليدها.
  - `accounting_office/services/reminder_texts.py` — نصوص التذكيرات وقوالبها.
  - `accounting_office/services/reminders.py` — حساب التذكيرات و`ready_to_send_payload`.
  - `accounting_office/services/reminder_log.py` — سجلّ التذكير وأفعاله.
  - `accounting_office/services/reminder_alerts.py` — تنبيهات التذكير والتصعيد.
  - `accounting_office/services/clients.py` — دورة حياة الزبون وبطاقته الضريبية وجهاته ومستلِمي التذكير.
  - `accounting_office/services/service_catalog.py` — كتالوج خدمات المكتب والباقات الجاهزة.
  - `accounting_office/services/client_services.py` — خدمات الزبون: الإضافة والدورية والإيقاف والباقات واقتراح الدورية.
  - `accounting_office/services/office_calendar.py` — لائحة المواعيد والتقويم والمواعيد وصفوف السجل.
  - `accounting_office/services/obligations.py` — الالتزامات والشغلات والتوليد والتحديث والمبالغ وصفوف العرض.
  - `accounting_office/services/today.py` — شاشة «اليوم» وتحديث المكتب والتنبيهات الداخلية والجرس.
  - `accounting_office/services/rule_overrides.py` — تعديل المكتب على اللائحة والتمديد وإعادة الحساب.
  - `accounting_office/services/custom_rules.py` — التزامات المكتب المخصّصة والأحداث.
  - `accounting_office/services/documents.py` — قائمة الأوراق والكتالوج والتوليد والحالات والملفات والحمولات.
- `accounting_office/deadlines.py` — المحرك النقي للمواعيد والفترات والتزام المكتب.
- `accounting_office/appointments.py` — المواعيد وتذكيرا المواعيد وإشعار الدفع.
- `accounting_office/client_books.py` — الشجرة والترقيم والحركات والعكس والقفل والاستيراد.
- `accounting_office/book_reports.py` — التقارير وض.ق.م والإهلاك ونتيجة الفترة.
- `accounting_office/book_rates.py` — نسب المصاريف وتجاوز المكتب وسجله.
- `accounting_office/book_imports.py` — استيراد الشجرة والأرصدة من Excel.
- `accounting_office/book_exports.py` — Excel والطباعة ورابط التقرير.
- `accounting_office/fees.py` — الاشتراكات والإضافات والمسودات.
- `accounting_office/fee_invoices.py` — الفاتورة الورقية: الترقيم والإلغاء والإشعار والتكميلية.
- `accounting_office/payments.py` — «اللي عليه» والدفعات والشطب والكشف والقبض.
- `accounting_office/office_journal.py` — القيد التلقائي والشيك والطرف.
- `accounting_office/dashboard.py` — لوحة المكتب وحارسها.
- `accounting_office/office_exports.py` — تصدير المكتب وروابط PDF.
- `accounting_office/self_obligations.py` — التزامات المكتب نفسه.
- `accounting_office/serializers.py` — شكل الـAPI والقناع.
- `accounting_office/views.py` — الـViewSets والترخيص والصلاحيات والعزل.
- `accounting_office/urls.py` — `SimpleRouter` بلا جذر.
- `accounting_office/apps.py` — تسجيل حارس سجل النشاط.
- `accounting_office/management/commands/refresh_accounting_offices.py` — أمر «حدّث المكتب».
- `accounting_office/migrations/` — الهجرات.
- `frontend_v2/services/accountingOfficeApi.ts` — عميل الواجهة.
- `frontend_v2/utils/accountingOffice.ts` — الدوال الخالصة.
- `frontend_v2/components/accounting-office/` — الشاشات.

## الـModels
- `OfficeClient` — زبون؛ `responsible` عضو شركة و`partner` طرفه.
- `TaxCard` — بطاقة OneToOne؛ بلا `rest_days`/`filing_method`.
- `Contact` — جهة؛ حقول الإذن وسحبه بتاريخيهما.
- `ClientContact` — ربط جهة؛ `primary_client_key` لرئيسية واحدة.
- `ClientReminderRecipient` — مستلم نوع تذكير؛ الغياب = الرئيسية.
- `OfficeSettingValue` — إعداد مكتب (`tenant, key` فريد).
- `ClientSettingOverride` — تخصيص زبون بمفتاح فريد.
- `OfficeService` — كتالوج بزرع idempotent وتعطل ولا تحذف.
- `ServicePackage` — قالب بخدمات وسعر مقترح مقنَّع.
- `ClientService` — خدمة زبون بفترة و`last_period_ours`.
- `ClientServiceFrequency` — دورية بتاريخ سريان وفرادة `(client_service, effective_from)`.
- `TaxThreshold` — سقف منصة بلا `tenant` و`amount` معفى من القناع.
- `DeadlineSchedule` — نسخة بلا `tenant` والسارية أكبر `version`.
- `DeadlineRule` — بشروط `CONDITION_KEYS` و`period_overrides` و`event_kind`.
- `OfficeRuleOverride` — تعديل إلحاقي بلقطة و`cleared` رجوع.
- `OfficeCustomRule` — بكود `office-<pk>` يعطل ولا يحذف.
- `ClientEvent` — حدث بلقطة؛ لا تعديل ولا حذف.
- `PeriodTask` — شغلة خدمة×فترة و`assignee=None` وراثة.
- `Obligation` — مصدر واحد وفرادة `(client_service, rule_code, period_end)` و`due_date=extended_to or actual_deadline`.
- `ObligationDateChange` — سجل إلحاقي لتغير التاريخ.
- `OfficeRefreshRun` — صف لكل (مكتب، يوم).
- `OfficeAlert` — لمستلم بفرادة `(tenant, recipient, kind, ref_key)` وبلا مبلغ.
- `ReminderTemplate` — نص لكل (نوع، لغة)؛ الغياب نص المنصة.
- `ReminderLog` — إلحاقي بلقطة و`reverts`؛ `client` PROTECT.
- `ReminderPostpone` — تأجيل إلحاقي؛ الساري أحدث صف.
- `OfficeHoliday` — عطلة (`tenant, date` فريد).
- `PlatformDocumentItem` — بند منصة بلا `tenant` بـ`default_status` و`card_conditions`.
- `OfficeDocumentItem` — بند مكتب بكود `office_doc_<pk>` يعطل ولا يحذف.
- `OfficeDocumentItemChoice` — تضمين/إخراج بند منصة.
- `ClientDocumentItemChoice` — خيار الزبون الغالب.
- `DocumentChecklistItem` — فرادة `(client, item_code, period_start)` ولقطة.
- `DocumentFile` — بحقول נספח ז؛ `file_url` لا يخرج.
- `DocumentRetentionRule` — مدة حفظ منصة بأساس ومصدر.
- `BookAccountTemplate` — شجرة منصة بلا `tenant`.
- `OfficeBookAccount` — نسخة المكتب بـ`is_edited`.
- `ClientBook` — OneToOne؛ `kind` و`kind_changed_on` و`fiscal_year_start` و`currency`.
- `ClientBookAccount` — حساب الزبون (`parent` FK) ونسبه.
- `ClientBookSequence` — عداد سنة بقفل وفرادة `(client, year)`.
- `BookEntry` — فرادة `(client, year, number)` و`reverses` OneToOne.
- `BookEntryLine` — بـ`tax_base`/`tax_amount` و`side_party`.
- `BookEntryDocument` — رابط أوراق الحركة؛ يعيده العكس.
- `ClientBookReport` — رابط تقرير على فترة محلولة.
- `BookExpenseRate` — لائحة نسب بلا `tenant`؛ «راجع» لا يحسب.
- `OfficeBookExpenseRate` — تجاوز مكتب على قيمة.
- `BookExpenseRateChange` — سجل إلحاقي لتعديل المكتب.
- `BookPeriodLock` — قفل فترة؛ الفتح يكتب `unlocked_*` ولا يمحو.
- `FeeSubscription` — اشتراك بسعر بتاريخ سريان `(client, starts_on)`.
- `ClientServicePrice` — OneToOne مع خدمة الزبون.
- `FeeExtraService` — بوجهة `next_month`/`standalone` و`billed_draft`.
- `FeeDraft` — مسودة شهرية بفرادة `(client, year, month)`.
- `FeeDraftLine` — بند بمصدره ومبلغ لقطة.
- `FeeInvoice` — لقطتا ضريبة و`is_tax_invoice=False` ثابتة.
- `FeeInvoiceSequence` — عداد قديم متقاعد.
- `FeePayment` — سند قبض بلا عملة ولا تعديل.
- `FeeReceiptSequence` — عداد إشعار سنوي بقفل وفرادة `(tenant, year)`.
- `FeePaymentAllocation` — تخصيص دفعة على مسودة؛ منه `remaining`.
- `FeeWriteOff` — شطب إلحاقي بسبب إلزامي؛ لصاحب المكتب.
- `FeeStatement` — هوية الكشف بفترة مجمدة بلا مبلغ.
- `OfficeSelfObligation` — التزام المكتب؛ لا `days_left`/`is_late` مخزنان.
- `ClientAppointment` — موعد بوقت ونوع وحالة؛ `confirmed_at` ختم التأكيد.

## دوال الـservices العامة
**`accounting_office/services/foundation.py`:** `visible_clients`/`visible_contacts`/`can_see_amounts`/`mask_amounts`.
**`accounting_office/services/office_settings.py`:** `resolve_setting`/`resolve_setting_for_clients`/`resolve_settings_for_clients`/`set_office_setting`/`reset_office_setting`/`set_client_setting`/`reset_client_setting`/`first_run_status`.
**`accounting_office/services/reminder_texts.py`:** `render_reminder_body`.
**`accounting_office/services/reminders.py`:** `ready_to_send_payload`.
**`accounting_office/services/reminder_log.py`:** `mark_reminders_sent`/`mark_reminders_manual`/`dismiss_reminders`/`postpone_reminder`/`undo_reminder_log`/`visible_reminder_logs`.
**`accounting_office/services/clients.py`:** `create_office_client`/`update_office_client`/`assign_office_client`/`end_office_client`/`reactivate_office_client`/`mark_client_delivered`/`update_tax_card`/`delete_contact`.
**`accounting_office/services/service_catalog.py`:** `ensure_default_services`/`create_office_service`/`update_office_service`/`delete_service_package`.
**`accounting_office/services/client_services.py`:** `add_client_service`/`stop_client_service`/`change_client_service_frequency`/`apply_package`/`overlapping_client_service`/`suggest_frequency`.
**`accounting_office/services/office_calendar.py`:** `frequency_on`/`schedule_for`/`rule_applies`/`client_deadlines`/`calendar_payload`/`deadline_rules_payload`.
**`accounting_office/services/obligations.py`:** `submit_obligation`/`mark_obligation_not_required`/`reopen_obligation`/`set_obligation_amount`/`set_obligation_client_paid`/`close_prior_obligations`/`assign_task`.
**`accounting_office/services/today.py`:** `refresh_office`/`ensure_office_refreshed`/`today_payload`/`alerts_payload`/`mark_alert_seen`/`mark_all_alerts_seen`.
**`accounting_office/services/rule_overrides.py`:** `set_rule_override`/`clear_rule_override`/`keep_rule_override`/`extend_obligation`/`clear_obligation_extension`.
**`accounting_office/services/custom_rules.py`:** `create_custom_rule`/`update_custom_rule`/`record_client_event`.
**`accounting_office/services/documents.py`:** `set_document_status`/`validate_document_size`/`validate_document_upload`/`create_document_file`/`delete_document_file`/`document_progress`.
**`accounting_office/deadlines.py`:** `compute_deadline`/`periods_for`/`service_periods`/`add_months`/`month_start_after`/`self_deadlines_for`/`self_deadline_due`.
**`accounting_office/client_books.py`:** `book_is_writable`/`create_book`/`ensure_client_tree`/`sync_client_tree`/`kind_on`/`create_entry`/`reverse_entry`/`generate_entry_lines`/`set_document_amounts`/`pending_entry_payload`/`opening_is_locked`/`lock_period`/`close_period_on_submit`.
**`accounting_office/book_reports.py`:** `period_for`/`fiscal_year_start`/`double_entry_start`/`book_start`/`report_payload`/`table_payload`/`vat_from_book`/`paper_input_rate`/`paper_input_tax`/`depreciation_payload`/`period_result`/`ReportImbalance`.
**`accounting_office/book_rates.py`:** `platform_rows`/`effective_row`/`set_office_rate`/`account_rate`/`recognised_vat_rate`.
**`accounting_office/book_imports.py`:** `template_bytes`/`parse_rows`/`assert_balanced`/`import_tree_and_balances`.
**`accounting_office/appointments.py`:** `create_appointment`/`reschedule_appointment`/`cancel_appointment`/`complete_appointment`/`send_appointment_confirmation`/`client_owes`/`appointment_reminder_candidates`/`deadline_reminder_candidates`/`payment_notices`/`payment_notice`/`payment_notice_attachments`/`payment_notice_tone`.
**`accounting_office/fees.py`:** `subscription_on`/`generate_fee_drafts`/`subscriptions_payload`/`drafts_payload`/`extras_payload`/`create_subscription`/`create_extra_service`/`set_client_service_price`/`can_approve_fee_drafts`/`approve_fee_draft`/`approve_all_fee_drafts`/`cancel_fee_draft`/`pending_drafts`.
**`accounting_office/fee_invoices.py`:** `issue_for_draft`/`cancel_invoice`/`invoice_was_sent`/`issue_credit_note`/`issue_supplementary`/`set_external_number`/`visible_invoices`/`invoice_row`/`render_sheet`/`printed_title`/`office_is_licensed`/`archived_rate`/`invoice_urls`/`strip_public_links`/`attach_invoice_links`/`invoice_text`.
**`accounting_office/payments.py`:** `client_due`/`client_due_map`/`client_due_tax_note`/`invoice_row`/`with_invoice_totals`/`next_receipt_number`/`create_payment`/`apply_open_credit`/`write_off_fee_draft`/`ledger_payload`/`receipt_payload`/`statement_payload`/`share_payment_receipt`/`share_client_statement`/`balance_reminder_candidates`/`statement_reminder_candidates`.
**`accounting_office/office_journal.py`:** `journaling_enabled`/`partner_for`/`post_payment_journal`/`post_writeoff_journal`/`post_invoice_journal`/`post_credit_note_journal`/`ensure_writeoff_account`/`journal_entry_ids`.
**`accounting_office/dashboard.py`:** `dashboard_payload`/`assert_dashboard_owner`/`can_read_dashboard`.
**`accounting_office/office_exports.py`:** `full_export_tables`/`full_export_bytes`/`create_full_export_link`/`client_names_rows`/`create_client_names_link`/`assert_owner`.
**`accounting_office/self_obligations.py`:** `sync_self_obligations`/`submit_self_obligation`/`dismiss_self_obligation`/`can_write_self_obligations`.
**`accounting_office/book_exports.py`:** `excel_bytes`/`whole_book_bytes`/`whole_book_tables`/`create_report_link`.

## أهم الـAPI endpoints
الجرد المولد في `docs/API_INDEX.md`؛ الكل تحت `/api/accounting-office/` بمصادقة عضوية الشركة، والترخيص 404 قبل الصلاحية 403، والقراءة لكل عضو والكتابة بمفاتيحها. غير البديهي:
- لا `DELETE` للزبون ولا لـ`services/` ولا لـ`custom-rules/` ولا لـ`document-items/` (405)؛ حذف الباقة مباح؛ و`settings/<key>/` و`deadline-rules/override/`/`clear-override/`/`keep-override/` و`reminder-templates/` و`office-holidays/` بمفتاح الإعدادات.
- `calendar/` و`clients/<pk>/documents/` و`ready-to-send/` قراءة خالصة؛ `today/` يشغل `ensure_office_refreshed`؛ `alerts/` للعضو وحده وتنبيه غيره 404؛ `documents/<row_id>/files/` رفع بحقول נספח ז و`document-files/<id>/download/` بايتات؛ `reminder-log/` بلا تعديل/حذف (405).
- `client-books/` بمعرف الزبون لا الدفتر؛ `entries/from-documents/` يشترط شهراً؛ `documents/<id>/amounts/` يكتب الأربعة؛ `entries/<id>/` قراءة فقط؛ `reports/<kind>/` و`share/`: الاختلال 409 و`share/` 403 بلا المبالغ و400 إن أطفئ الرابط.
- `fees/` بلا `POST`/تعديل/حذف/تفصيل للدفعة؛ `approve/`/`approve-all/`/`cancel/` بدور الاعتماد؛ `write-off/` لصاحب المكتب؛ `external-number/` الباب الوحيد للرقم؛ `exports/full/`/`full-link/`/`client-names/` و`dashboard/` للمالك؛ `self-obligations/` سجل مستقل.

## الأدوار والصلاحيات (#272)

- `core/access.py`: `manager` مالك، `office_manager` يختفي بلا ترخيص الوحدة، `accountant`، `viewer`.
- مفاتيح: `office.clients.write`/`all`/`assign`، `office.amounts.view`، `office.settings.manage`.
- الكتابة بالمفاتيح و`solo` إخفاء واجهة (18–21، 29–31).

## الخدمات والباقات وخدمات الزبون (#273)

- `OfficeService` كتالوج بزرع idempotent، `ServicePackage` قالب، `ClientService` اشتراك؛ والتطبيق نسخ.
- `ClientServiceFrequency` بتأريخ سريان و`frequency_on` و`status_on(day)` و`overlapping_client_service`.
- `suggest_frequency` وسقوف `TaxThreshold` (41–49).

## لائحة المواعيد والمحرّك والتقويم (#274)

- `DeadlineSchedule` بلا `tenant` والسارية أكبر `version`؛ سنة بلا نسخة «تقديرية»؛ `DeadlineRule` بـ`CONDITION_KEYS`.
- `compute_deadline` نقية: القانوني فرسمي ففعلي بالتمديد فداخلي بأيام الإعداد والعطلة.
- `service_periods` و`calendar/` بلا مبلغ بمدى ≤62 يوماً (50–56).

## الالتزامات والشغلات ومحرّك «حدّث المكتب» (#275)

- `Obligation` التزام محفوظ و`PeriodTask` شغلة خدمة×فترة و`get_or_create` بفرادة.
- `_deadline_items` مولّد واحد و`refresh_office` idempotent بلا ساعة و`OfficeRefreshRun` يومي.
- «انقدّم» نهائي و`refresh_accounting_offices` يدوي (56–61).

## التأخير بدرجتين والتنبيهات والجرس (#276)

- `_badge_keys`: أحمر `late` و`due_date`، أصفر `late_internal` و`task.internal_deadline`، `near` 0..6؛ `week` نافذة مستقلة.
- `OfficeAlert` لمستلم بفرادة مرجع ونوع وتوليد `refresh_office` بـ`bulk_create`.
- `alerts_payload` تسقط المحسوم وتتبع الرؤية والجرس `frontend_v2/components/accounting-office/OfficeAlertsBell.tsx` بـ`badge` و`opens` (62–70).

## تعديل المكتب على اللائحة، والتمديد، والتزامات المكتب، والأحداث (#277)

- `OfficeRuleOverride` إلحاقي بلقطة و«رجّع» `cleared`؛ `OfficeCustomRule` يعطل ولا يحذف.
- `_deadline_result` مصدر الحساب و`_recompute_obligations` لغير المقدم فقط.
- نسخة أحدث تنقل غير المقدم وتنبّه `schedule_dates_changed` و`record_client_event` يولّد التزام الحدث X+30.

## قائمة الأوراق وشبكة الأشهر (#278)

- ثلاث طبقات: `PlatformDocumentItem` وقالب المكتب وخيار الزبون `ClientDocumentItemChoice`؛ `_document_items_for` الواحدة.
- `_generate_document_rows` في `refresh_office` تولّد فترة انتهت `get_or_create`؛ الحالات أربع و`set_document_status` يلزم القناة.
- `DocumentFile` بحقول נספח ז؛ «ناقصه أوراق» بـ`document_progress` (22–26، 74).

## الرواتب — متابعة الاستحقاق (#279)

- مواعيد الاستحقاق فقط و`CADENCE_SEMIANNUAL` دورية سطر بأيام إعداد الربعي.
- هجرة `0009`: إسرائيل v2 (`il_bl_126_semiannual`) وفلسطين v3 (`ps_payroll_annual_statement` بـ`needs_review`).
- `_assert_payroll_frequency` شهرية أو كل شهرين و`PAYROLL_OBLIGATIONS_KEY` في `rule_applies`.

## التذكيرات والرسائل — «جاهز للإرسال» (#280)

- `_reminder_candidates` عند القراءة: `period_end + start_days` ثم آخر صف + `interval_days` بسقف `max`.
- الفترة بطرفين والرسالة لكل مستلم بلغته؛ الحواجز (`OfficeHoliday` و`ReminderPostpone` والإذن) تسقط اليوم فقط؛ النص `ReminderTemplate` و`str.replace`.
- `ReminderLog` إلحاقي والتصعيد `reminder_limit_reached`/`_owner` (75–81).

## المواعيد وتذكيرا الموعد والموعد الرسميّ (#281)

- `ClientAppointment` بوقت وثلاث حالات بلا حذف؛ `send_appointment_confirmation` يكتب `ReminderLog` ويختم `confirmed_at`.
- `reschedule_appointment` يمسحه؛ ومولدا الموعد والرسمي يعيدان `ReminderCandidate` ونافذة الموعد `slot_day - appointment_reminder_days`.
- بند لكل (زبون، فترة) للرسمي بأقرب موعد وآخر لكل (زبون، يوم) للموعد؛ والمبلغ في النص استثناء بلا `office.amounts.view`.

## إشعار الدفع — مركَّبٌ على «موعد رسمي قريب» (#285)

- `payment_notice_attachments`: إشعار واحد لكل (زبون، تاريخ استحقاق) على أول بند موعد رسمي بعد الحواجز.
- شرط السطر `pending` و`client_paid=False` ومبلغ غير صفر؛ واستعلامان للأزواج والروابط.
- ألوان `payment_notice_tone` وإعداداته الثلاثة؛ وورقة `payment_notice` بلا قيد.

## دفتر الزبون (#286 — الجزء أ: الخادم)

- `ClientBook` OneToOne يوجد مع مسك الدفاتر؛ الشجرة نسخة واحدة وتكتمل بـ`sync_client_tree`؛ والإيقاف يمنع الكتابة.
- الانتقال بسيط←مزدوج من بداية سنة و`kind_on` بتاريخ الحركة.
- `book_entry_method` و«للإدخال» بـ`pending_entry_payload` والأوراق رابط `BookEntryDocument`.

## بنودُ الحركة من الورقة (#286 — الجزء ج)

- حقول الورقة `amount` قبل الضريبة و`tax_amount` و`vat_rate` و`side_party`؛ والإجمالي مجموعهما.
- `generate_entry_lines` و`ENTRY_KIND_ACCOUNTS` (بيع 1300/4100، شراء 5200/2100، مصروف 5100/1100، بنك 1200/1100، يومي 1100/4100) والضريبة على `2200`.
- البسيط سجل أحادي بلا سطر ضريبة وسطر نقد 1100؛ `set_document_amounts` يكتب الأربعة وورقة الحركة الحية ترفض التعديل.

## تقارير دفتر الزبون (#288 — الجزء أ: الخادم)

- `accounting_office/book_reports.py` قراءة محضة: البسيط ثلاثة والمزدوج أربعة وثامن مشترك ض.ق.م للفترة.
- من الحركات الحية و`period_for` من بداية السنة المالية للدفتر والقص معلن.

## مستخرجات دفتر الزبون (#288 — الجزء ب-١: Excel وطباعةٌ ورابطُ مشاركة)

- `accounting_office/book_exports.py` بعلامة «نسخة عمل» (88).
- `whole_book_bytes`/`print_book` للدفتر كاملاً مع كشف لكل حساب له حركة والتقرير المكسور يصدَّر برسالته.
- `ClientBookReport` بفترة محلولة وحراس رابطه في (88).

## دفتر الزبون (#288 — الجزء ب-٢: القيدُ اليدوي والأرصدةُ والاستيراد والسنةُ المالية)

- `manual`/`opening` بدور المدير/المالك فقط (403 لغيرهما) والافتتاحي يقفل بأول حركة.
- `import_tree_and_balances` يستورد الشجرة والأرصدة في معاملة واحدة بتحقق كامل ويكتب `opening` عبر `create_entry`.
- `fiscal_year_start` و`currency` على `ClientBook` و`period_for` تقرأ الأولى؛ والمنتهي للقراءة فقط.

## الأتعاب — الاشتراك والمسودّات والاعتماد (#282، الجزء أ١: الخادم)

- `fee_method` إعداد مكتب←زبون («اشتراك» أو «سعر لكل خدمة»، و`hourly` مرفوضة 400) و`fee_auto_approve` مقفل.
- `subscription_on` بأكبر `starts_on` لا يتجاوز آخر الشهر والتناسب بأيام الشهر و`generate_fee_drafts` شهرياً بفرادة `(client, year, month)`.
- `billed_draft` يربط الإضافة بمسودة والاعتماد دور بقفل؛ `fee_draft_pending` بعد ثلاثة أيام.

## الدفعات و«اللي عليه» وكشف الحساب (#283، الجزء أ: الخادم)

- نماذج الدفعات بلا أعمدة «مدفوع/متبقّي»؛ (93) و`client_due_tax_note` خارج `due`.
- `create_payment` تخصيص صريح أو الأقدم أولاً و`allocations: []` لا تخصيص؛ `apply_open_credit` بعد الاعتماد.
- `write_off_fee_draft` لصاحب المكتب (92) و`ledger_payload` فلترة وترقيم ولا تفصيل للدفعة (404).

## إشعارُ القبض وكشفُ الحساب — المستندان ورابطاهما (#283، الجزء ب)

- `receipt_payload`/`statement_payload` مصدر الأرقام والنوعان `fee_receipt`/`fee_statement` في `docshare`.
- إشعار القبض `print/` بيانات والرقم المخزن يقرأ والشيك من `Cheque` الذي أنشأه الترحيل.
- كشف الحساب يرتب الحركات الثلاث والرصيد الجاري و`due` من `client_due` والفترة ترشح الصفوف و`FeeStatement` يجمد الفترة.

## تذكيرُ «اللي عليه» والكشفُ الشهري وحجبُ التسليم (#283، الجزء ج)

- `balance_reminder_candidates` من آخر فاتورة صادرة حية واستحقاقها `issued_at + 7`، درجتان 3 ثم 7 بسقف 2 تعد من `ReminderLog` و`undo` يعيد.
- `statement_reminder_candidates` يوم 1 بمفتاح الشهر وسقف 1 من `statement_payload` بعد الحواجز ويدمج أو يبقى.
- `delivered_on` في `ActivityLog` (94).

## القيدُ التلقائيُّ للدفعات والشطب (#284 — الجزء أ: الخادم)

- `accounting_office/office_journal.py`: مدين حساب الطريقة ÷ دائن الذمم بوسم الطرف، ومدين حساب الشطب ÷ دائن الذمم عبر `post_journal`.
- `METHOD_ACCOUNT_KEYS`: نقد 1101، تحويل/بطاقة 1102، شيك 1107، ذمم 1103، إيراد 4102، شطب 5290 تحت «52».
- `partner_for` من `OfficeClient.partner` والشيك بـ`ensure_incoming_cheque` قبل القيد؛ `office_journal_enabled` يطفئ القيد والشيك.

## الشاشات — «جاهز للإرسال» وسجلُّ التذكيرات (#280، الجزء الثاني)

- `frontend_v2/components/accounting-office/OfficeReadyToSendScreen.tsx` على `/accounting-office/ready-to-send`؛ الأفعال: واتساب، تلفون/زيارة، تأجيل، شيل.
- كل بند يحمل `tax_system` زبونه و`commonTaxSystem` تشترط اتفاق النظام وإلا `null`.
- سجل التذكيرات بـ`reverts_id` و«ما انبعتت» على `sent`/`manual` غير المُبطَلين؛ والإعدادات تعرض قفل `reminder_auto_send`.

## لوحة صاحب المكتب (#289)

- `accounting_office/dashboard.py` يبني `dashboard_payload` للمالك وحده من `client_due_map` وشارة «اليوم» و`pending_drafts`.
- عتبتا الاحمرار `dashboard_late_share_percent` و`dashboard_late_ratio` والواجهة تقرأ `thresholds`.
- `GET dashboard/` للمالك (المحاسب 403) و`clients/<pk>/assign/` بمفتاح الإسناد والكلفة ثابتة (89).

## التشغيل والنسخ وبيان الزباين والتزامات المكتب نفسه (#290)

- `accounting_office/office_exports.py` تسع جداول بـ`tenant=tenant` وحارس مالك ثلاثي ورابطاه `doc_id=tenant_id` لا من الباب العام.
- `accounting_office/self_obligations.py` و`deadlines.OFFICE_SELF_DEADLINES`: التزامات المكتب (91)، ومنها بيان أسماء زبائن PS في 31 آذار.
- `official_invoicing`/`auto_send` مقفلان و`data_export_reminder` يولّد `data_export_due` شهرياً بمفتاح شهر.

## الاعتماديات
**يعتمد على:** `tenants` (`Tenant` و`UserCompanyMembership` و`COMPANY_TEMPLATES` و`TenantBook`)؛ `core` (`require_module` و`core.access` و`ApiAuthAndUser` و`core.activity` و`core.terminology`)؛ `partners` (الطرف وحساب ذمته)؛ `accounting` عبر واجهته العامة (`accounting/api.py` و`accounting/services.py` لا `accounting.models`)؛ `docshare` (`docs/modules/docshare.md`)؛ `frontend_v2` (`frontend_v2/services/restApi.ts` و`frontend_v2/utils/printReport.ts`).
**يعتمد عليه:** لا شيء بعد؛ لا استيراد من الموديول خارج شاشته ووثيقته، وكل ما يأخذه من `core` واجهة عامة بلا داخليات فلا سطر `ignore_imports` في `.importlinter`.

## قواعد لا يجوز كسرها
تفصيل كل قاعدةٍ ونصّها الكامل في `docs/history/modules/accounting_office.md` تحت الرقم نفسه.
1. الإعداد بـ`resolve_setting` بترتيب شغلة←زبون←مكتب←افتراضي بلا قراءة خام؛ `accounting_office/services/office_settings.py` (`resolve_setting`)؛ `accounting_office/tests/test_settings_guard.py`.
2. دفتر الزبون لا يمرّ بمحرك القيود: `accounting_office/client_books.py` (`create_entry`) و`accounting_office/models.py` لا يستوردان `accounting.services` ولا `post_journal` ولا `JournalHeader`/`JournalLine`؛ `accounting_office/tests/test_client_books.py`.
3. قائمة الزبائن تستعلم المحلل استعلامين ثابتين؛ `accounting_office/services/office_settings.py` (`resolve_setting_for_clients`).
4. كل كتابة إعداد تتحقق بـ`validate_value` من النوع والاختيارات والمستوى وإلا 400؛ `accounting_office/settings_registry.py` (`validate_value`).
5. تغيير النظام الضريبي للزبون، أو للمكتب على زبائنَ لا تخصيصَ لهم، يمسح التصنيفين الخارجين عن اختياراته في المعاملة؛ `accounting_office/services/office_settings.py` (`_propagate_tax_system`).
6. لا زبون قبل أول تشغيل و`create_office_client` يرفض 400؛ `accounting_office/services/clients.py` (`create_office_client`).
7. الزبون ليس Partner ولا شركة ولا PracticeClient بلا حقل ربط؛ المحلان زبونان؛ `accounting_office/models.py` (`OfficeClient`).
8. لا حذف للزبون (405) والمنتهي يبقى ببطاقته و`ended_on` و«أعِد» يمسح التاريخ، والحدثان يُكتبان في سجل النشاط (`log_activity`) بالفاعل؛ `accounting_office/views.py` (`OfficeClientViewSet`).
9. لا حذف ولا تعديل للفاتورة (405)؛ والإلغاء قبل إنشاء الرابط وحده (بعده 400)، ويردّ 409 قبل الرابط إن كان عليها إشعار دائن حيّ أو تخصيص دفعة أو شطب حيّ؛ والتصحيح بإشعار أو فاتورة تكميلية. و`is_tax_invoice=False` وسطر النفي ثابتان والعنوان بلا ادعاء ضريبي، وكلُّ قارئٍ للعنوان يمرّ بـ`printed_title` لا `invoice.title` خامّاً؛ `accounting_office/fee_invoices.py` (`cancel_invoice`، `printed_title`)؛ `accounting_office/tests/test_fee_invoices.py`.
10. **ضريبةُ التصحيح لقطةٌ من الأصل:** الإشعار الدائن والتكميلية يُرحَّلان بـ`enforce_licence=False`، فإطفاءُ `office_licensed_dealer` بعد الإصدار لا يُسقط ضريبتهما، والإصدارُ الجديد يبقى محكوماً بالمفتاح؛ `accounting_office/fee_invoices.py` (`issue_credit_note`).
11. **القناعُ يحجب الرابط لا المبلغ وحده:** بلا `office.amounts.view` لا رابطَ `/s/` ولا مشاركة (`accounting_office/fee_invoices.py` (`invoice_urls`))، وتُحذف روابط `docshare` من `ReminderLog.body` ويبقى المبلغ؛ و`masked` وسيطٌ إلزاميٌّ بلا افتراضي في `accounting_office/services/reminder_log.py` (`reminder_log_row`).
12. الترقيم على `TenantBook` بدفتري الفاتورة والإشعار بلا فجوة والفترة المقفلة لا تحرق رقماً؛ `accounting_office/fee_invoices.py` (`_next_number`).
13. الجهة المربوطة لا تحذف (400) حتى تفك؛ `accounting_office/services/clients.py` (`delete_contact`).
14. قيد الدفعة أو الشطب يُرحَّل داخل معاملة إنشاء الصفّ وفشلُه يُرجع الصفّ كلّه، إلا أن يكون `office_journal_enabled` مطفأً فلا قيد؛ وكلّه عبر `post_journal` بلا استيراد `accounting.models`؛ `accounting_office/office_journal.py` (`post_payment_journal`).
15. وسم الطرف على سطر الذمم وحده ويمنعه `post_journal` على غيره؛ `accounting_office/office_journal.py` (`post_payment_journal`).
16. لا `UniqueConstraint(condition=…)` (MySQL يتجاهله) بل عمود مولد وفرادة؛ `core/tests/test_conditional_uniqueness.py` (`test_no_unique_constraint_in_the_repository_carries_a_condition`).
17. كل نموذجٍ يحمل `tenant` ويفلتر عليه `get_queryset`، وكل مرجعٍ في جسم الطلب (زبون، جهة) يجب أن يخصّ الشركة و`Contact` من شركةٍ أخرى يُرفض قبل إنشاء أي رابط، والابنة تملؤه من الزبون وترفض المخالف؛ `accounting_office/models.py` (`_fill_tenant_from_client`).
18. `visible_clients` مصدر الرؤية؛ بلا `office.clients.all` ترى `responsible=user` أو المحول له شغلة وغيرك 404؛ `accounting_office/services/foundation.py` (`visible_clients`).
19. `visible_contacts` مصدر رؤية الجهات: المربوطة بزبون تراه أو غير المربوطة فقط وإلا 404؛ `accounting_office/services/foundation.py` (`visible_contacts`).
20. سجل نشاط الزبون محروس بـ`visible_clients` فغير الرائي 404؛ `accounting_office/apps.py` (`ready`).
21. `mask_amounts` مصدر القناع والمبلغ المحجوب `null` في الردّ، والكتابة بلا `office.amounts.view` 403 ولا تمسّ المبلغ المخزَّن حين تُحفظ حقولٌ أخرى، وكل مفتاح مبلغ في `AMOUNT_KEYS`؛ `accounting_office/services/foundation.py` (`mask_amounts`)؛ `accounting_office/tests/test_amounts_guard.py`.
22. `DocumentChecklistItem` لقطة تنسخ الاسم والخدمات و`get_or_create` لا يعيد الكتابة؛ `accounting_office/models.py` (`DocumentChecklistItem`).
23. `_document_items_for` وحدها للانطباق والحمولات تقرأ المحفوظ؛ `accounting_office/services/documents.py` (`_document_items_for`).
24. رفع الملف/حذفه لا يمس الحالة و`file_url` لا يخرج والتقديم بايتات؛ `accounting_office/services/documents.py` (`document_file_payload`).
25. «ناقصه أوراق» تحسب عند القراءة بـ`document_progress` باستعلامين ثابتين؛ `accounting_office/services/documents.py` (`document_progress`).
26. مدد الحفظ بيانات منصة في `DocumentRetentionRule` وv1 لا يحذف ولا يحسب تاريخاً؛ `accounting_office/models.py` (`DocumentRetentionRule`).
27. الاعتماد لدوري `manager`/`office_manager` بقفل، ولا حذف ولا تعديل لمسودة، وغيرُ المرئية 404 قبل سؤال الدور؛ `accounting_office/fees.py` (`can_approve_fee_drafts`).
28. السعر صف بتأريخ `(client, starts_on)` والمسودة لقطة وغير المفوتر ينتظر بـ`billed_draft` والتناسب بأيام الشهر وعلى حدود الاشتراك؛ `accounting_office/fees.py` (`subscription_on`).
29. الكتابة بمفاتيحها: `office.clients.write` للزبائن و`office.settings.manage` للكتالوج والإعدادات و`office.clients.assign` للتحويل؛ `accounting_office/views.py`.
30. المسؤول عضو شركة (`is_tenant_member`) و`QuerySet.update()` لا يمرّ بالنموذج فلا يحرسه، والمنشئ مسؤولٌ إن كان عضواً، والتحويل يقفل ويسجل ولا حدث للتكرار؛ `accounting_office/models.py` (`is_tenant_member`).
31. الترخيص بعد المصادقة و404 قبل 403 و`SimpleRouter` بلا جذر؛ `accounting_office/urls.py`.
32. `TaxCard` بلا `rest_days`/`filing_method` فهما إعدادان؛ `accounting_office/models.py` (`TaxCard`).
33. لا عمل قبل اختيار النظام الضريبي و`first_run_status` الحاكم؛ `accounting_office/services/office_settings.py` (`first_run_status`).
34. **إعدادٌ بلا افتراضيٍّ لا يُمسح:** `reset_office_setting` يرفض `tax_system` و`office_size`، و`reset_client_setting` يفحص المستوى كـ`set_client_setting`، وطرفا نافذة الإرسال يحرسهما `_assert_send_window` في الكتابة وفي المسح؛ `accounting_office/services/office_settings.py` (`reset_office_setting`).
35. `resolve_settings_for_clients` تفحص عضوية الزبون ومستوى المفتاح قبل القراءة؛ `accounting_office/services/office_settings.py` (`resolve_settings_for_clients`).
36. تعديل الزبون وبطاقته معاً ففشل البطاقة لا يبقي الاسم؛ `accounting_office/services/clients.py` (`update_office_client`).
37. تبديل النظام قراءة ثابتة ثم UPDATE للبطاقات المتغيرة؛ `accounting_office/services/office_settings.py` (`_propagate_tax_system`).
38. سقوف المبيعات والموظفين (0..32767) تتحقق في الخدمة (400)؛ `accounting_office/services/clients.py` (`_clean_tax_card_fields`).
39. `ClientContact` يرفض جهةً من مكتبٍ آخر و`ClientReminderRecipient` يرفض ربطَ زبونٍ آخر، ويملآن `tenant` من الزبون؛ `accounting_office/models.py` (`ClientContact`).
40. التسميات من الخادم إلا لغتي الجهة و«مالك» في شاشة الأدوار؛ `frontend_v2/components/accounting-office/OfficeClientFile.tsx`.
41. دورية الخدمة تُضاف بتاريخ سريان ولا تُعدَّل، و`frequency_on` وحدها تقرأ دورية اليوم: صفٌّ سرى تاريخُه لا يُعاد كتابته (400) والمستقبليّ يُستبدل، وتغييرٌ قبل `starts_on` أو بعد `ends_on` مرفوض؛ `accounting_office/services/client_services.py` (`change_client_service_frequency`).
42. `stop_client_service` يكتب `ends_on` ويُبقي الصفّ، ولا DELETE لـ`ClientService` في الـAPI؛ والإيقاف مرّة واحدة (الثاني 400) ولا يسبق سريان دورية مسجَّلة، و`overlapping_client_service` وحدها تمنع تداخل الفترات؛ `accounting_office/services/client_services.py` (`overlapping_client_service`).
43. حالة الخدمة نسبة إلى اليوم (`status_on`)؛ `accounting_office/models.py` (`ClientService`).
44. «من أي فترة المكتب مسؤول» أول الشهر دائماً؛ `accounting_office/services/client_services.py` (`add_client_service`).
45. الباقة تنسخ لا تربط والمعطلة والمتداخلة تُبلَّغ في `skipped` بسببهما؛ `accounting_office/services/client_services.py` (`apply_package`).
46. `TaxThreshold` بيانات منصّة بلا `tenant` تُقرأ بسنة اليوم؛ وإن غابت السنة يُؤخذ آخر سقفٍ سابق ويُعلَن «تقديري». وتجاوزُ المعفى سقفَه يضيف «راجع التصنيف» بلا أرقام، و`amount` معفى من القناع لأنه سقفٌ منشور؛ `accounting_office/models.py` (`TaxThreshold`).
47. `suggested_price` مبلغ مقنَّع وكتابته بلا `office.amounts.view` 403؛ `accounting_office/services/service_catalog.py` (`package_payload`).
48. الكتالوج والإعدادات بـ`office.settings.manage` وخدمات الزبون بـ`office.clients.write` مع الرؤية ويحرس المفتاح لا الدور؛ `accounting_office/views.py`.
49. لا حذف لخدمة كتالوج بل تعطيل و`ClientService.service` على `PROTECT` تاريخها؛ `accounting_office/models.py` (`OfficeService`).
50. لا تاريخ قانوني في الكود (لا أرقام إلا 0 و1 و12)؛ `accounting_office/deadlines.py` (`compute_deadline`)؛ `accounting_office/tests/test_deadlines.py`.
51. اللائحة منصة لا تعدل (نسخة أعلى تسود والتقديري بلا تعديلاته) وشروطها `CONDITION_KEYS` وتعديل المكتب إلحاقي و«رجّع» `cleared`؛ `accounting_office/models.py` (`DeadlineRule`).
52. `submitted` لا يمس تاريخه بتحديث أو تعديل مكتب أو تمديد؛ `accounting_office/services/obligations.py` (`submit_obligation`).
53. التمديد يحرك `due_date` وحده والأصفر على `task.internal_deadline`؛ `accounting_office/services/rule_overrides.py` (`extend_obligation`).
54. `GET calendar/` لا يكتب ولا يحمل مبلغاً ولا يجهز الكتالوج؛ `accounting_office/services/office_calendar.py` (`calendar_payload`).
55. سياسة الراحة لكل نظام (فلسطين `warn` وإسرائيل `postpone_client`) و`rest_day_only` لراحة الزبون؛ `accounting_office/deadlines.py` (`compute_deadline`).
56. التقويم والتحديث يقرآن المولد `_deadline_items` نفسه؛ `accounting_office/services/today.py` (`refresh_office`).
57. «حدّث المكتب» idempotent واليوم يُمرَّر صريحاً (`timezone.localdate()` عند حدود الطلبات لا `date.today()`) ومعاملة لكل زبون وصف يومه واحد والصف القائم لا يحدث إلا غير المقدم لنسخة جديدة؛ `accounting_office/services/today.py` (`refresh_office`).
58. **ما حان وقتُه = `period_end < day` لا `actual_deadline`:** الأحمر من `due_date` والأصفر من `task.internal_deadline` عند القراءة، و`week` نافذةٌ على `due_date` مستقلةٌ عن الشارة؛ `accounting_office/services/today.py` (`refresh_office`).
59. «انقدّم» نهائي والمبلغ يقفل عنده و`client_paid` حرة؛ `accounting_office/services/obligations.py` (`set_obligation_amount`).
60. `last_period_ours=False` تسقط آخر فترة ولا تحذف والمنتظر «مش لازم»؛ `accounting_office/services/client_services.py` (`stop_client_service`).
61. لا مجدول في المستودع و`refresh_accounting_offices` يدوي يشغّله cron الخادم (خطوة نشر) و`ensure_office_refreshed` لأول فتح؛ `accounting_office/management/commands/refresh_accounting_offices.py` (`Command`).
62. الدرجتان مشتقتان وشارة واحدة بالأولوية و`week` نافذة مستقلة؛ `accounting_office/services/today.py` (`today_payload`)؛ `accounting_office/tests/test_alerts.py`.
63. التنبيه مرة لكل (مستلم، نوع، مرجع) والنوع الجديد في `OFFICE_ALERT_KIND_CHOICES`؛ `accounting_office/models.py` (`OfficeAlert`).
64. المحسوم يستبعد عند القراءة ولا يحذف ويعود برجوع الحالة؛ `accounting_office/services/today.py` (`alerts_payload`).
65. **«صاحب المكتب» تعريفٌ واحد** (`MANAGER_ROLE`) في `_office_owner_ids` لا يُعاد في نقطةٍ أو شاشة؛ ومستلم التنبيه `task.effective_assignee` وإلا صاحب المكتب بلا تكرار؛ `accounting_office/services/alerts.py` (`_office_owner_ids`).
66. `visible_alerts` تسقط المحسوم وغير المرئي و`mark_all_alerts_seen` عليها وحدها؛ `accounting_office/services/today.py` (`mark_all_alerts_seen`).
67. التنبيه بلا مبلغ نصاً وحمولة ونموذجاً؛ `accounting_office/models.py` (`OfficeAlert`).
68. الجرس لمكتب مرخص وللعضو تنبيهاته وحدها (غيره 404)؛ `accounting_office/views.py`.
69. الواجهة لا تعرف الأنواع و`kind_label`/`badge`/`opens` من الخادم؛ `accounting_office/services/today.py` (`alert_row`).
70. `_recompute_obligations` وحدها تعيد حساب التزامٍ محفوظ، دفعةً واحدة وبدالّة المحرّك نفسها؛ وممنوع `UPDATE … WHERE id IN (SELECT …)` من الجدول نفسه (MySQL 1093): تُقرأ المعرّفات أولاً ثم يُكتب؛ `accounting_office/services/rule_overrides.py` (`_recompute_obligations`).
71. دورية الرواتب شهرية أو كل شهرين و`_assert_payroll_frequency` النقطة الواحدة يمرّ بها مسارا الكتابة (إضافة الدورية وتغييرها المؤرَّخ) والرفض قبل أي كتابة؛ `accounting_office/services/client_services.py` (`_assert_payroll_frequency`).
72. إعداد التزامات الرواتب في `rule_applies` وحدها والمحفوظ لا يمسح بتقليصه؛ `accounting_office/services/office_calendar.py` (`rule_applies`).
73. نصف سنوي دورية سطر لا خدمة وأيامه من إعداد الربعي؛ `accounting_office/models.py` (`DeadlineRule`).
74. `default_status` لبند المنصة وحده وبند المكتب «مطلوبة» و«مش لازمة» لا تعد مطلوبة؛ `accounting_office/models.py` (`PlatformDocumentItem`).
75. التذكير يحسب عند القراءة بلا عمود ولا مهمة؛ `accounting_office/services/reminders.py` (`_reminder_candidates`).
76. **`ReminderLog` إلحاقيٌّ:** لا يُعدَّل ولا يُحذف؛ الإبطالُ صفُّ `undo` يشير بـ`reverts` إلى الأصل، وإبطالُ `undo` يردّ 400، والعدّ يستثني المُبطَل، و`dismissed` يعيد المؤقّت ولا يُعدّ و`manual` يُعدّ كالإرسال؛ `accounting_office/models.py` (`ReminderLog`).
77. جهةٌ بلا إذن، أو نوعُ التذكير ليس في `consent_types` عندها، لا تدخل «جاهز للإرسال» أبداً، و`allows_reminder` السؤال الوحيد؛ والسحب يُكتب بتاريخه وصاحبه ولا يمحو تاريخ الإذن، والجهة الجديدة تأخذ `reminder_default_consent_types` نسخةً عند الإنشاء؛ `accounting_office/models.py` (`Contact`).
78. نص التذكير لا يمر بـ`str.format` بل `str.replace` والرمز المجهول يرفض؛ `accounting_office/services/reminder_texts.py` (`render_reminder_body`).
79. `reminder_auto_send` مقفل على `False` و`True` ترفض 400؛ `accounting_office/services/office_settings.py` (`set_office_setting`).
80. الحواجز تسقط بند اليوم فقط ويعود أول يوم مسموح ولا تقويم عطل وطني؛ `accounting_office/services/reminders.py` (`_reminder_candidates`).
81. القائمة لكل مستلم لا زبون والنص بلغته والكلفة ثابتة؛ `accounting_office/services/reminders.py` (`ready_to_send_payload`)؛ `accounting_office/tests/test_reminders.py`.
82. **نسبةُ الضريبة غير مؤرَّخة:** `archived_rate` يأخذ `default_vat_rate` وقت الإصدار ويؤرخها في `FeeInvoice.tax_percent` بلا جدول تاريخي؛ `accounting_office/fee_invoices.py` (`archived_rate`).
83. نسبة المصروف تُقرأ من الحساب إن كُتبت عليه، وإلا من تجاوز المكتب (بسبب وسجلّ إلحاقيّ)، وإلا من لائحة المنصّة؛ ونسبةُ «راجع» لا تدخل حساباً وحسابُها يرفض التوليد، و`null` الصريح يمحو نسبة الحساب فيعود للّائحة؛ `accounting_office/book_rates.py` (`account_rate`، `effective_row`).
84. نسبة الاعتراف بض.ق.م تُجمَّد على سطر المدخلات وقت التوليد، وغيرُ المعترف به يُضاف إلى الكلفة، و`vat_from_book` يقرأ المجمَّد لا نسبة الحساب اليوم؛ `accounting_office/book_reports.py` (`paper_input_tax`).
85. إعداد `book_close_on_submit` (مفعَّل افتراضياً) يجعل «انقدّم» يقفل الفترة، والإدخال داخلها 400؛ ولا يفتحها إلا المدير أو المالك بسببٍ مسجَّل، ولا يكون للفترة إلا قفلٌ نشط واحد يُفحص تحت `select_for_update`؛ `accounting_office/client_books.py` (`lock_period`، `reopen_period`).
86. التقارير تقرأ الحركات الحيّة وحدها؛ والدفتر المحوَّل إلى مزدوج تبدأ تقاريره المزدوجة من 1 يناير سنة `kind_changed_on` ويُعلَن القصّ، واختلال الميزان 409، والقناع يشمل المبالغ المتداخلة؛ `accounting_office/book_reports.py` (`double_entry_start`، `report_payload`).
87. ض.ق.م الفترة من `tax_base`/`tax_amount` والمستحق مخرجات − مدخلات معترف بها؛ `accounting_office/book_reports.py` (`vat_from_book`).
88. `book_exports` لا يحسب شيئاً: الطباعة وExcel من `table_payload`؛ ورابط التقرير يشترط مفتاح الكتابة ومفتاح المبالغ وإعداد `office_report_pdf_link`، ولا يُنشأ من الباب العام؛ `accounting_office/book_exports.py` (`create_report_link`).
89. اللوحة لصاحب المكتب وحده، و`due_total` فيها من `client_due_map` والسالب يدخل الجمع، والصفّ يحمرّ بتجاوز إحدى العتبتين؛ `accounting_office/dashboard.py` (`dashboard_payload`).
90. **التصدير الكامل لصاحب المكتب وحده:** جداوله محصورة بحارسٍ ثلاثي، ونوعا رابطه لا يُنشآن من الباب العام، وتذكيره شهريٌّ بمفتاح الشهر؛ `accounting_office/office_exports.py` (`full_export_bytes`).
91. `OfficeSelfObligation` سجل مستقل ولائحته في `deadlines.OFFICE_SELF_DEADLINES` وكتابته لدور معتمد؛ `accounting_office/self_obligations.py` (`sync_self_obligations`).
92. `write_off_fee_draft` لصاحب المكتب وحده على مسودّة معتمدة بسبب غير فارغ ومبلغ ≤ المتبقي ولا يمحو صفاً؛ `accounting_office/payments.py` (`write_off_fee_draft`).
93. `client_due` بالإجمالي شامل الضريبة والسالب رصيد دائن لا يقص و`allocations: []` لا تخصيص والرصيد يستهلك بعد الاعتماد؛ `accounting_office/payments.py` (`client_due`).
94. **حجبُ التسليم مطفأٌ افتراضاً:** مفعَّلاً، يردّ تسليمُ زبونٍ عليه رصيد 400، ومطفأً لا يتغيّر الردّ؛ `accounting_office/services/clients.py` (`mark_client_delivered`).
95. `create_entry` يرقّم الحركة تحت قفل لا بـ`MAX+1`، و`reverse_entry` يقفل الأصل قبل الفحص و`reverses` واحد-لواحد، وحركتا `manual` و`opening` لا يكتبهما إلا المدير أو المالك؛ `accounting_office/client_books.py` (`create_entry`، `reverse_entry`).

## الاختبارات المهمة
كلها تحت `accounting_office/tests/` عدا الأخير:
- البوابة والأدوار والقناع: test_module_gate.py، test_roles.py، test_amounts_guard.py، test_settings_guard.py، test_clients.py، test_contacts.py.
- الإعدادات والمواعيد: test_settings.py، test_services.py، test_deadlines.py.
- الالتزامات والجرس والـAPI: test_obligations.py، test_obligations_api.py، test_schedule_overrides.py، test_schedule_overrides_api.py، test_alerts.py، test_alerts_api.py.
- الأوراق والرواتب: test_documents.py، test_documents_api.py، test_payroll.py.
- المواعيد والتذكيرات والإشعار: test_appointments.py، test_reminders.py، test_reminders_api.py، test_payment_notice.py.
- الدفتر وتقاريره ومخرجاته: test_client_books.py، test_book_entry_generation.py، test_book_imports.py، test_book_reports.py، test_book_outputs.py.
- الأتعاب ودفعاتها وقيدها: test_fees.py، test_fee_invoices.py، test_fee_documents.py، test_payments.py، test_office_journal.py.
- اللوحة والتصدير والتشغيل: test_dashboard.py، test_office_exports.py، test_self_obligations.py.
- الواجهة: `frontend_v2/utils/accountingOffice.test.ts`.
