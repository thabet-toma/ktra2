# frontend — ملف التاريخ (النصّ الكامل قبل تنحيف DOCS-5)

هذا الملف أرشيف النصّ الكامل لوثيقة الموديول: القصص والأسباب والتفاصيل التي أُخرجت من الخريطة الحيّة في DOCS-5 (2026-12-19).
الخريطة الحيّة وقواعدها وقائمة الملفات والاختبارات في `docs/modules/frontend.md`؛ أرقام القواعد (1..21) هنا مطابقة لها؛ 1..14 بنصّها الأصلي، و15..21 قواعد استُخرجت في DOCS-5 من أقسام الميزات، وكلٌّ منها يحيل إلى قسمه، وكل قاعدة تُقرأ في موضعها (§1..§21).
> النصّ أدناه منسوخ حرفياً من `docs/modules/frontend.md` قبل التنحيف؛ ما فيه من مراجع تاريخية أو أرقام أسطر يصف لحظته، والكود هو المرجع عند التعارض.

## قواعد لا يجوز كسرها — النصّ الكامل

- **بابا إنشاء الشركة يختاران السنة المالية (#213-أ)**: `onboarding/FirstCompanyOnboarding.tsx` و`layout/CompanySwitcher.tsx` يعرضان **حقلَ تاريخ** (`<input type="date">`) افتراضُه أوّلُ كانون الثاني من السنة الجارية ومنتقيَ «شهرية/سنوية»، والقاعدةُ المشتركة (الافتراض · الحدّان 2000–2100 · التحقّق) في `utils/fiscalYearChoice.ts` وحدها فلا تفترق الشاشتان. الحقلُ **لا يقدر على تخطّي الفترة**: الخادم يزرعها دائماً، وما تختاره الشاشة **تاريخُ البدء** وتفصيلُه. و**البدءُ من أيّ تاريخ** لا من كانون الثاني وحده: سنةٌ ماليةٌ تموزيّة خيارٌ قياسيّ يقبله الخادمُ (`fiscal_start`). وبابٌ ثالثٌ للسنوات التالية: `frontend_v2/components/accounting/FiscalPeriodsPage.tsx` — حقلُ تاريخٍ أيضاً، افتراضُه **اليومُ التالي لآخر فترةٍ قائمة** (`nextFiscalStart`) فيُكمل إيقاعَ الشركة بضغطةٍ واحدة بدل أن يفترض كانونَ الثاني ويتقاطع. و`CompanyManagementModal.tsx` ليس باب إنشاءٍ أصلاً (يبدّل قالب شركةٍ قائمة) فلا حقلَ فيه؛ ودفترُ العميل (`ClientBooksPanel`) يُنشأ من نقطة `managed-books/` فيأخذ افتراضَ الخادم — سنةُ اليوم شهرياً — عمداً: ليس للمكتب قرارٌ في سنة دفتر زبونه عند فتحه.
- **طريقُ الخروج من دفتر العميل لا يعتمد على مفتاح جلسةٍ وحده** (بلاغ المالك): `insideManagedBook` (`contexts/CompanyContext.tsx`) شرطُها الثاني «للعودة وجهةٌ معروفة» = `managedBookOffice()` **أو** `officeTenantId`. كانت تقرأ مفتاح الجلسة وحده، فمن فتح الدفتر بالرابط أو فقد مفتاح تبويبه بقي داخله بلا زرِّ خروج وطريقُه الوحيد مبدّلُ الشركات فوق — **وهو لا يعرض الدفتر أصلاً** (الدفاتر مستثناة من `my-companies`). و`officeTenantId` وجهةٌ صحيحة تماماً: `loadCompanies` تبحث عن المكتب **المالك** للشركة النشطة في كل مكاتب المستخدم لا تكتفي بالأول. والزرّ الآن في موضعين: شريط `ManagedBookBanner` (`layout/AppLayout.tsx`) وأعلى قائمة `CompanySwitcher` — حيث يبحث عنه المستخدم فعلاً.

1. **حارس الشاشة في `App.tsx` صلاحيةٌ لا دور** (ISSUE #62): `canView(appView)`
   لا `currentUser!.role !== "manager"` — نفس المفتاح الذي يحكم الرابط في
   `Sidebar.tsx` (`utils/viewPermissions.ts` — `VIEW_PERMISSIONS`). قناتان
   مختلفتان تعنيان رابطاً يُرى ولا يُفتح، وهو ما كان يقع لدور «محاسب» في كل شاشة
   محاسبة. **وقبل الاستبدال تأكّد من وجود مفتاحٍ للشاشة**: `canView` تعيد `true`
   لشاشةٍ بلا مفتاح، فاستبدالٌ أعمى يفتحها للجميع بدل أن يضبطها. الشاشة التي
   رابطها نفسه محكومٌ بالدور مباشرةً (`client-books`، شاشات `sql-*`) تبقى على
   حارس الدور — لا قناتين هناك أصلاً.
   **والرفضُ صفحةٌ لا سقوطٌ صامت (C2-5)**: فرعُ «لا يملك» في كل حارس صلاحية
   (`canView`/`canPerm`) يُصيِّر `components/shared/NoPermissionPage.tsx` — «لا تملك
   صلاحية عرض هذه الشاشة» باسمها من `VIEW_LABELS` وزرّ العودة للرئيسية — لا
   `Dashboard` تحت رابطٍ لم يتغيّر. `can()` تبقى `true` قبل وصول الصلاحيات فلا
   تومض الصفحة أثناء الإقلاع، والصفحة نفسها تعرض المؤشّر ما دام `loading` (إعادة
   التحميل تُبقي القديمة). قناعُ القالب وحرّاسُ السوبر أدمن والدور لا تمرّ بها.
2. **`tsc` لا يفحص خصائص JSX** — لا `@types/react` في المشروع. مكوّن يستقبل prop
   لا يمرّره أحد يبقى ميتاً بلا شكوى. **تحقّق من المستدعي بالقراءة** بعد أي تغيير
   على واجهة مكوّن.
3. **كل رقم عبر `utils/formatNumber`** — لا `toFixed(2)` ولا `toLocaleString`
   للمبالغ (مصدر أصفار زائدة متكرّر).
4. **التواريخ عبر `utils/formatDate`** — `toLocaleDateString` بلغة عربية يعطي
   هجرياً/أرقاماً هندية حسب إعداد الجهاز.
5. **Tailwind فقط — لا inline styles.** وانتبه: قواعد `tbody td` خارج الطبقات في
   `index.css` تُبطل أصناف Tailwind على خلايا الجداول. **ولا تخترع رمز لون**:
   `bg-[var(--اسم-غير-معرَّف)]` يمرّ في البناء وفي كل اختبار ويسقط إلى **شفّاف**
   عند العرض. وقع فعلاً في `ScanLookupPanel` (`--color-bg` لا وجود له؛ المعرَّف
   `--color-surface`) فكانت اللوحة زجاجاً — أمسكه تصويرُ العنصر وحده. القائمة
   المعرَّفة في `styles/index.css`.
5.1. **لوحةٌ تُولَد من الترويسة تحتاج `createPortal`** — الترويسة عنصرٌ
   `sticky` بـ`z-index`، أي **سياق تكديس**، فطبقةٌ `fixed` بداخلها تبقى محبوسةً
   فيه مهما رُفع رقمها. `ScanLookupPanel` يُحقن في `document.body`.
6. **لا تتبُّعَ لاختيارٍ بالفهرس — بالمعرّف دائماً.** كان `KitDocumentShell`
   و`KitTabs` يحفظان التبويب النشط رقماً، فإدراج تبويب في الوسط وقت التشغيل
   يزيح كل ما بعده ويقفز بالمستخدم إلى شاشة أخرى. القاعدة كلّها الآن في
   `frontend_v2/utils/tabSelection.ts` (`resolveActiveTabKey`): اختيار المستخدم
   أقوى، ثم الطلب الخارجي (`initialTab` / `?tab=`)، ثم أول تبويب — وحذفُ التبويب
   النشط يسقط إلى الأول لا إلى لوحة فارغة. وبها صار `initialTab` يُطبَّق **متى
   ظهر تبويبه** لا في أول رسمة وحدها، فالرابط العميق لم يعد يضيع على شاشةٍ تبني
   تبويباتها بعد الجلب. نفس عائلة «حقن أعمدة الشبكة بالمفتاح لا بالفهرس».
6.1. **قِس السطح المتحرّك بمقاييس التخطيط لا بالصندوق المرئي.** النافذة العائمة
   تدخل بـ`scale(.97)`، و`boundingBox()` يقرأ التحويل فيعطي عرضاً متذبذباً؛
   `offsetWidth/offsetLeft` لا يراه. أوقع هذا اختبار السحب مرّتين قبل أن يُصحَّح.
6.2. **حارس التكافؤ يلزمه عضويةُ شركة في مُحاكيه.** `feature-parity-census`
   يُحاكي كل نداء API بـ`[]`؛ وحين دخلت شاشة «لنُنشئ شركتك الأولى» (7923721،
   2026-07-22) بعد تسجيل خط الأساس (70f10c7، 2026-07-21) بيوم، صار التطبيق يقف
   عليها فلا يُرسم `AppLayout` إطلاقاً: ينتظر كل هدفٍ 15ث ثم يُسجَّل skipped،
   وتنتهي مهلة الاختبار (78 × 15ث) **قبل** بلوغ المقارنة. تعطّل الحارس شهراً
   بصمت. المُحاكي الآن يردّ عضويةً واحدة على `/api/tenants/companies/my-companies/`.
   **و«مدير» بلا مفاتيح ليس مديراً**: كان يردّ `{is_manager: true, permissions: []}`،
   و`PermissionsContext.can()` تقرأ المجموعة وحدها بعد التحميل، فكلُّ شاشةٍ محروسة
   (`utils/viewPermissions.ts`) مُنعت وسُجّل ما رُسم مكانها — خطُّ الأساس حمل 36 شاشةً
   من 69 بلا حقلٍ واحد و16 شاشةً متطابقةً حرفاً. الحمولةُ الآن من
   `e2e/manager-permissions.ts` (`managerPermissionsBody`) التي تقرأ مفاتيحَ كتالوج
   `core/access.py` (`PERMISSIONS`) نفسِه، ومعها ردودُ **كائنٍ** لنقاطٍ يُسقط `[]`
   عندها التطبيقَ كلَّه (`/api/dashboard/`، `/api/pricing/plans/`، `/api/my-plan/usage/`،
   `/api/accounting/vat-report/`). والمعترِضُ يطابق روابطَ API وحدها (دالّةٌ لا `**/*`)،
   وإلا عبرت وحداتُ Vite كلُّها المعترِضَ مع كلّ تنقّل وتجاوزت الجولةُ مهلتها؛
   و`PARITY_MODE=record` يرفض الكتابة إن فشل تنقّلٌ واحد (تسجيلٌ جزئيّ = شاشاتٌ
   خارج المقارنة إلى الأبد).
   **القاعدة**: أي بوابةٍ جديدة أمام الغلاف (اشتراك، عضوية، صلاحية، تحقّق) تلزمها
   إضافةٌ مقابلة في مُحاكي الإحصاء، وإلا عمي الحارس بلا أن يحمرّ — **وبعد كلّ
   إعادة تسجيل تُعدّ الشاشاتُ بلا حقولٍ والمتطابقةُ حرفاً** قبل الاعتماد.
7. **نوافذ الكاش تُفرَغ بعد نجاح الكتابة لا قبلها**، ومع عدّاد أجيال كي لا يعيد
   طلبٌ طائر ملأها بقيمة قديمة (`inventoryApi.ts`, `tenantSettingsApi.ts`).
8. **ما يخصّ المستخدم لا يُدرَج في قوائم الشركة** — مكانه «حسابي»
   (`components/personal/MyAccountPage.tsx`، مسار `/my-account`، مدخله بطاقة
   المستخدم أسفل `Sidebar.tsx`). بندٌ شخصي بين شاشات الشركة يوحي بأنه بيان
   شركة، والحدّ بين المال الشخصي ومال الشركة حدٌّ محاسبي قبل أن يكون حدَّ تنقّل.
9. **النصّ الطويل داخل خلية قائمة يُقصّ، والقصّ يختلف باختلاف ما يُقصّ.** النصّ
   الحرّ (اسم مورد، وصف طلبية) يقع عليه `.ktra-cell-clip` — سطر واحد و«…» في
   الذيل والكامل في `title`. أما **رقم المستند** فما يميّزه تسلسلُه لا بادئتُه:
   في قائمةٍ كلُّ صفوفها `IQ-00xx` تكون البادئة والأصفار ثلثَي الخانة بلا معلومة.
   فالمعروض تسلسلٌ وحده عبر `utils/documentNumberDisplay.ts`
   (`documentSerialDisplay` — `IQ-0006` ← `6`) والكامل في `title` وفي البحث،
   وتُترك المساحة للصورة التي هي المميِّز البصري للصفّ. والحارس على القائمة لا
   على الصفّ: إن جعل الاختصارُ صفّين متطابقين (شاشة الشراء تخلط `PQ` و`PO`)
   تعود القائمة كلّها إلى الرقم الكامل بالقصّ الأوسط (`elideDocumentNumber` —
   من الوسط لأن الذيل يميّز السجلّ والصدر يميّز النوع). وبلا قصٍّ أصلاً يلتفّ
   الرقم سطرين ويزاحم ما بجانبه في الخلية.
10. **كل مسار حفظ له ثلاث حالات مرئية، والصمت ليس حالة.** جارٍ الحفظ (زرّ معطّل)
   · نجح · فشل **مع السبب**. الجديد يمرّ عبر `hooks/useSave.ts`
   (`useSave` — يدير `saving` ويلتقط الخطأ ويستخرج `fieldErrors`)، والقائم
   السليم يبقى كما هو. وعند الفشل **لا تُغلق النافذة ولا تُصفَّر المدخلات ولا
   تُفقد مراجع المرفقات** — المستخدم يصحّح من حيث وقف. سبب الفشل يُعرض في لافتة
   **ثابتة** لا في `toast`: الأخير يختفي بعد ثوانٍ فيترك المستخدم أمام نموذج
   ممتلئ بلا تفسير. وما له حقل مرئي من `err.fieldErrors` يُعرض بجانبه عبر
   `components/ui/FieldError.tsx`، والباقي في اللافتة.

11. **لا `alert` ولا `confirm` ولا `prompt` من المتصفح** — `useToast` ·
   `useConfirm` · `components/common/PromptDialog.tsx`. القاعدة مفروضة آلياً في
   `eslint.config.js` (`npm run lint`) بقاعدتين معاً: `no-restricted-globals`
   للاستدعاء المجرّد، و`no-restricted-properties` لتهجئة `window.*` /
   `globalThis.*` — والأولى وحدها عمياء عن `window.prompt(...)`، وهي التهجئة
   التي أخفت أربعة ملفات مالية عن الجرد اليدوي. بعد أن كانت
   مكتوبة بلا حارس فخُرقت في 36 ملفاً — منها شاشات مالية تأخذ رقم قيد يومية
   وعدد شيكات من `window.prompt`.

12. **لا `<input type="file">` جديد لصورة** — `FileDropZone` وحده، ولا مستمع `paste`
   خاصّ بشاشة: `usePasteZone` أو غلافها. مستمعٌ ثانٍ خارج السجلّ يعني لصقةً برابحين.

13. **الإنشاء حيث انتهى البحث — والمعرَّف يعود إلى الحقل الذي ناداه.** حقلُ طرفٍ
   أو منتجٍ داخل مستند يُكتب فيه (`KitAutocomplete`)، وآخرُ سطرٍ في قائمته
   «إضافة «ما كُتب»» يفتح نافذة الإنشاء **بالاسم معبّأً**؛ ونفسه في
   `KitIndexPicker` عبر `onCreate` حين لا يُرجع البحث شيئاً. وبعد الحفظ لا
   يكفي `setXId(created.id)`: القوائم تصل من الشاشة الأمّ بعد بثّ `eventBus`،
   فيبقى الحقل **فارغاً ومعرَّفه مسنَد** حتى تصل — وعلى شركةٍ فوق سقف
   `lookup` (500) لا تصل أبداً. الصفُّ المُنشأ يُدرَج في حالةٍ محلية تُدمَج مع
   الخاصية (`extraCustomers` / `extraProducts` في `SalesInvoiceEditor.tsx`).
   **ونافذةٌ تُفتح من الحقل مباشرةً يجب أن تُعطَّل معها لوحةُ مفاتيح المستند**
   (`useKitKeymap({ enabled })`) وإلّا صفّر `Esc` داخلها المستندَ كلَّه.

14. **الشريط (ISSUE #83) فرعان في `Sidebar.tsx` — لا مسارٌ ثالث.** `shell`
   (`usePermissions()`) موجودٌ ⇒ يُرسَم من `buildShellSections` (مجموعاته
   وترتيبه وتسمياته من البيان)؛ غائبٌ (`general`، وهو الغالبية) ⇒ الفرع
   القديم **حرفاً بحرف بلا لمسة واحدة**. مجموعات القالب اليدوية
   («المبيعات»/«العملاء»/… حتى «التقارير») لم تُحذف — تعيش الآن داخل فرع
   `else` وحده. الأزرار العامة (المعرض، من نحن، تواصل، إدارة المهام…) خارج
   الفرعين، مشتركة بلا تكرار — **باستثناءين مقصودين لمنع رابطٍ مكرَّر
   بمعنى**: زرّ «الإعدادات» العام يختفي إن كانت «الإعدادات» إحدى مجموعات
   البيان (`manifestCoversSettings`)، وزرّ «وضع المحاسب» (A5) يختفي مع
   البيان (لا مجموعة محاسبةٍ يدوية يعيد ترتيبها). **مفتاحا «الرئيسية»
   و«دفاتر عملائي» كانا مقصورين على المدير بلا مدخلٍ في كتالوج الصلاحيات** —
   `buildShellSections` تُطبّق القاعدة نفسها (`managerOnlyViews`) وإلا
   انفتح البندان لكل الأدوار بمجرّد دخولهما البيان.

15. نصّها الأصلي في قسم «الوضع السهل» — قناعُ عرضٍ فوق نفس الواجهة أدناه.
16. نصّها الأصلي في قسم «اختيار الحساب — الغرض لا شرطٌ لكل شاشة» أدناه.
17. نصّها الأصلي في قسم «مسودّات المستندات المحلية — «ما كُتب لا يضيع» (ISSUE #118، مواصفة #109)» أدناه.
18. نصّها الأصلي في قسم «التبويبات المتصفّحية — «من أين جئتُ» و«إلى أين أرجع»» أدناه (فقرة «قواعد هذه المنطقة»).
19. نصّها الأصلي في قسم «T-WIN — النوافذ العائمة وشريط الإجراءات» أدناه.
20. نصّها الأصلي في قسم «صفحات الإعدادات — فهرسُ بطاقاتٍ يُفتح واحدُها (#75/#69)» أدناه.
21. نصّها الأصلي في صفّ «SEO الصفحات العامة» من «أهم الملفات» أدناه.

## النصّ الأصلي لباقي الأقسام

## الغرض

الـSPA كاملةً: React 19 + TypeScript 5.8 + Vite 6 + Tailwind 4. تتحدّث مع Django
عبر `/api/` حصراً.

**الملفات مباشرةً تحت `frontend_v2/` — لا مجلد `src/`.**

## أهم الملفات

| المسار | الغرض |
|---|---|
| `frontend_v2/App.tsx` | الجذر: التوجيه، 97 صفحة lazy، تركيب السياقات |
| `frontend_v2/services/restApi.ts` | **الـbase client** — مهلة 30ث، إعادة محاولة GET، ترويسات الشركة/الفرع |
| `frontend_v2/services/` | 52 ملفاً — خدمة لكل دومين (`salesApi`, `accountingApi`, `inventoryApi`, `dealsService`…) |
| `frontend_v2/components/kit/` | **عُدّة الواجهة المشتركة**: `KitDocumentShell`, `KitDenseTable`, `KitDocumentView`, `KitAutocomplete`, `KitFloatWindow` |
| `frontend_v2/utils/windowGeometry.ts` · `frontend_v2/hooks/useDragResize.ts` | **هندسة النوافذ العائمة**: القصّ والسحب والتحجيم والحفظ (`ktra:win:<الاسم>`) + جهة إرساء الشريط |
| `frontend_v2/components/layout/ActionBarRail.tsx` | **شريط الإجراءات القابل للإرساء** — يمين/يسار رفّاً عائماً، أو أفقياً في شريط العنوان |
| `frontend_v2/components/layout/QuickAccessBar.tsx` · `frontend_v2/utils/quickBarPref.ts` | **شريط الوصول السريع** (رجوع + المسار + الاختصارات + مرسى المرشد) — يُطوى بضغطة أو `Ctrl+F1`، والتفضيل لكل مستخدم |
| ~~`ClientBooksPanel` · `managedBooks` · `managedBooksApi`~~ ✅ **حُذفت في `#291`** | **دفاتر عملاء المكتب (ISSUE #65)**: اللوحة الواحدة تُركَّب في القشرتين (قسم «دفاتر عملائي» في `/office` وشاشة `client-books` في قشرة الشركة)، و`pickOfficeTenant` تحسم الشركة التي تلعب دور المكتب. قالبها **الوحيد** `client_book` (ISSUE #81 ثم بلاغ المالك، `DEFAULT_CLIENT_BOOK_TEMPLATE` في `utils/companyTemplates.ts`): كان منتقياً بثلاثة خيارات يفتح خياراه الآخران نظاماً تجارياً كاملاً للزبون، فصار سطراً يقول القالب لا `select` — وكذلك في `components/accountant/office/OfficeExternalClientPage.tsx` التي كانت تفتح افتراضياً على `general`. الخادم يفرض القاعدة نفسها (`assert_book_template`، 400) فالمنتقي عرضٌ لا حارس. ومقابلها `SELF_SERVE_COMPANY_TEMPLATES` في أبواب إنشاء الشركة الثلاثة (`onboarding/FirstCompanyOnboarding.tsx` · `layout/CompanySwitcher.tsx` · `layout/CompanyManagementModal.tsx`) — بلا `client_book` |
| `frontend_v2/contexts/` | 9 سياقات: `Auth`, `Company`, `Permissions`, `Appearance`, `SessionSettings`, `Theme`, `Toast`, `Confirm`, `PriceVisibility` |
| `frontend_v2/utils/navAccess.ts` | اشتقاق القائمة: الصلاحية + قناع «الوضع السهل» — **نقطة التركيب الوحيدة** |
| `frontend_v2/utils/uiMode.ts` | «الوضع السهل»: `SIMPLE_VIEWS` وقناع العناصر (`SIMPLE_MASK`, `SIMPLE_HIDDEN_COLUMNS`, `showAdvanced`, `visibleColumns`) وcache بمفتاح الشركة |
| `frontend_v2/hooks/useSimpleUi.ts` | **غلاف قناع العناصر الوحيد** — `show()` للحقول والأزرار والتبويبات، `columns()` لأعمدة الجداول |
| `frontend_v2/components/ui/FieldHint.tsx` · `frontend_v2/constants/simpleHints.ts` | أيقونة «؟» ونصوصها — **كل النصوص في الملف الثاني وحده** |
| `frontend_v2/components/accounting/AccountTreePicker.tsx` | **اختيار الحساب في كل الشاشات**: `AccountTreePicker` (النافذة) و`AccountTreeField` (بديل `<select>`) |
| `frontend_v2/components/accounting/DocumentCodingPage.tsx` | **ISSUE #85 — الترميز الدفعي**: شبكةٌ واحدة كثيفة (`KitGrid`) لا نمط عمودين، فوق `POST vouchers/batch-save/` و`coding-rules/` اللتين بنتهما #84؛ الحساب يُقترح من الطرف فور كتابته (قابلٌ للتجاوز بالكتابة فوقه بلا سؤال)، و«ناقِش» على الصفّ يفتح `ReviewQuery` القائم (`accountantApi.createReviewQuery`) لا محادثة جديدة. **متابعة #85**: عمود «طريقة الدفع» (نقد افتراضاً/على الحساب) — `frontend_v2/utils/codingRowPaymentMethod.ts` (`paymentFieldsForRow`) يرفق صفّ النقد بصندوق الشركة الافتراضي (`utils/cashBox.ts`) إن عُرف، ويترك الحقل للخادم إن غاب |
| `frontend_v2/utils/accountTree.ts` | منطق الشجرة: الفهرس، البحث، القصّ بالغرض (`accountMatchesPurpose`, `buildAccountSelectable`) |
| `frontend_v2/components/inventory/CategoryTreeSelect.tsx` · `frontend_v2/utils/categoryTree.ts` | **C1 — منتقي شجرة التصنيفات** بمكوّنٍ واحد يوزّع على وضعين مستقلّين: `single` (حقلٌ يعرض المسار الكامل، ولوحةٌ تُرسم عبر بوّابةٍ على `body` بـ`position:fixed` — النمط نفسه في `KitAutocomplete` — فلا تُقصّ داخل نافذةٍ فيها `overflow-hidden` وتطفو فوق النوافذ النمطية بـ`z-[10000]` (مستوى `.ktra-autocomplete-pop`)، فيها بحثٌ بالمسار وتصفّحٌ قابلٌ للطيّ ومسحٌ يعيد `null`، وتفتح على المحدَّد فتُوسّع أسلافه بـ`ancestorIds` وتُبقي تبويب صفّه عليه، وإنشاءٌ بموضعٍ صريح «تحت المحدَّد/بجانبه/رئيسي» لمن يملك `inventory.item.manage` — وبلا محدَّد يعود الموضع «رئيسياً» فلا يُرسَل موضعٌ معطَّل) و`multi` (صناديقُ اختيارٍ ثلاثية الحالة، «تحديد الكل/إلغاء الكل»، بحثٌ يفتح الفروع المطابقة، عدّادُ منتجاتٍ اختياري، وملخّصٌ حيّ «التصنيفات المحدّدة: N · المنتجات: M» يُحصي المؤشَّر الموجود في القائمة وحده). **دلالة الاختيار:** كل عقدةٍ مؤشَّرة تعني منتجاتها **المباشرة** — تأشيرُ الأب يؤشّر أحفاده، وإلغاءُ ابنٍ يجعل الأب «جزئياً» وتبقى منتجاته المباشرة مشمولة. **`restrictTo`** يقصر `multi` على نطاقٍ (نطاق رابط الجرد) ويُعيد ربط كل عقدةٍ بأقرب أبٍ **مسموح** (`restrictCategories`)، فتبديل الأب وإلغاؤه دورةٌ مغلقة داخل النطاق، والقيمة لا تحمل معرّفاً خارج النطاق: ما جاء فيها من خارجه (نطاقٌ ضاق بعد الحفظ) يُسقَط عند أوّل تبديل، و«تحديد الكل/إلغاء الكل» يستبدلان القيمة، ويبدأ نطاقُه بمساراته مفتوحة (`restrictPathKeys`) فيُرى المسموح بلا فتح الجذور يدوياً. **الخوارزمية في `utils/categoryTree.ts` وحدها:** `visibleTreeRows` (الصفوف الظاهرة) · `restrictCategories` · `checkStates` (حالة كل العُقد في مرورٍ واحد، مكافئةٌ لـ`checkState` حتى في حلقة بيانات) · `toggleSubtree` · `searchCategories` · `categoryKey` · `PATH_SEPARATOR`، محروسةٌ من الحلقات ومختبرةٌ بـ`node --test`؛ والمكوّن رسمٌ Tailwind بمتغيّرات `--ktra-*` (inline style واحد لإحداثيات البوّابة المحسوبة فقط) ولوحةُ مفاتيح واعيةٌ بالاتجاه من `getComputedStyle`: ↑/↓ وHome/End، واليسار في RTL يفتح/يدخل واليمين يطوي/يصعد (وفي LTR معكوسان)، Enter أو Space يختار في `single` وSpace يؤشّر في `multi` (Enter لا يؤشّر)، وEnter/Space على سطر مسارٍ يفتحه أو يطويه، وEsc يغلق ويعيد التركيز للحقل. **و`multi` كسب أربع خصائص اختيارية (ST-2) لا يراها مستدعٍ لا يمرّرها فتبقى نوافذ أخرى (رابط الموظف) بلا فرقٍ في DOM:** `partialIds` يُرسم بها التصنيف «جزئياً» حين يقول `checkStates` إنه `off` (تصنيفٌ فيه منتجاتٌ مختارةٌ صريحة وليس مشمولاً بكامله — الحالة تُشتقّ من التأشير وحده في `checkStates` فلا تُمَسّ)، و`renderRowAction` زرٌّ في الصفّ نفسه يُرسم داخل عنصرٍ يوقف انتشار **النقر والمسافة/Enter** عنه وحدها فلا يُبدَّل التأشير بفتح منتجاته، وما عدا ذلك يصعد كما هو (`Esc` إلى النافذة فتُغلق، والأسهم إلى الشجرة)، و`renderRowPanel` لوحةٌ في `<li role="none">` **شقيقةٍ** للصفّ (خارج `rows`، فلا تعرفها `visibleTreeRows`)، و`onKeyDown` الشجرة يتجاهل ما ليس من صفّ `treeitem` (`closest('[role="treeitem"]')`) فأحداثُ اللوحة — مسافةُ بحثها وأسهمه وHome/End — لا تُلغى ولا تخطف التركيز ولا تُؤشّر الصفّ النشط، و`onClearAll` يُنادى بعد «إلغاء الكل» لأن اختيار المستدعي الصريح لا يعرفه `onChange` وحده |
| `frontend_v2/components/inventory/StocktakeCountLinksDialog.tsx` · `frontend_v2/components/inventory/PublicStocktakeCountPage.tsx` · `frontend_v2/utils/stocktakeCountLinks.ts` | **K4 — سطحا رابط عدّ الموظف على عقد K3**: نافذة المدير فوق `StocktakeDialog` (اسمٌ إلزامي، صلاحية 1/3/7، ونطاقٌ افتراضيّه الجرد كلّه؛ «تقسيم على أكثر من موظف؟» يكشف `CategoryTreeSelect` بوضع `multi` **مقصوراً على تصنيفات بنود هذا الجرد** — `stocktakeCountScopeIds` تُبقي التصنيف المباشر وأسلافه للسياق، و`filterCountLinkCategoryIds` ترسل ما له بندٌ مباشر فقط لأن الخادم يرفض غيره؛ اختيارٌ بلا معرّفٍ صالح يعطّل الإنشاء برسالة «لا بنود في هذا الاختيار»، والبنود بلا تصنيف تُعدّ في «كل الجرد» وحده) وبعد النجاح بطاقةُ `${origin}/count/<token>` مع «نسخ» (Clipboard + توست «نُسخ الرابط») و«واتساب» (`wa.me/?text=` مرمَّز) و**بلا QR** (لا مكتبة QR في المشروع)، وقائمةُ «روابط هذا الجرد» بالحالة العربية (`لم يبدأ`/`يعدّ`/`أنهى`/`منتهٍ`/`مُبطَل`) والتقدّم `X / Y` والانتهاء بـ`formatDate`، والنسخ/واتساب للحيّ والمكتمل وحدهما، والإبطال بتأكيدٍ ثم تحديث الصفّ من ردّ الخادم. والصفحة العامة `/count/:token` **خارج `AuthProvider`/`CompanyProvider`** مع `ToastProvider`+`ConfirmProvider`، تُحمَّل كسولاً، **ليست في `constants/publicPages`** وتحمل `noindex`؛ تطلب `fetch` عارياً بـ`API_BASE` و`credentials:'omit'`، وتعرض الرأس والتقدّم والبنود مجمّعةً بالمسار (وعناوين لاصقة و«بدون تصنيف» أخيراً) مع بحثٍ و«غير المعدود فقط» وكمية النظام والفرق الملوّن وحالة السطر، بلا أيّ رقمٍ ماليّ. حفظٌ تلقائي مؤجَّل 1500ms بدفعاتٍ ≤500 وطلبٍ واحد في الطيران، و`localStorage` (`ktra.count.<token>`) للأسطر المتّسخة يُطبَّق فوق الخادم ويُرسل فوراً، والكمية تُرسل **نصّاً** (`canonicalQuantityText`: بلا أصفارٍ زائدة ولا `Number`، و14 رقماً صحيحاً حدُّ العمود و15 خطأٌ محلي، وفاصلة الآلاف `1,250` خطأٌ لا كسر 1.25)، و400 تُوزَّع على أسطر الدفعة بالعنوان وتُحجب حتى تتغيّر **فقط إن كانت قيمتها الحالية هي المرسلة** وإلا تُترك وتُرسل في الدورة التالية، وردّ `ignored > 0` (سطرٌ خرج من النطاق بعد فتح الصفحة) لا يعلّم شيئاً «✓» ولا يمحو النسخة المحلية بل يُظهر «تغيّر نطاق الجرد — أعد تحميل الصفحة» ويوقف الطابور حتى `load()`، والخطأ المحلي (سالب/نص) يُضاف إلى المحجوب فتقول «انتهيت» «صحّح الأسطر المعلَّمة بخطأ» لا «تعذّر الحفظ»، و429/الشبكة شريطٌ وإعادةٌ بعد 10 ث، و410 شاشة انتهاء، و«انتهيت» يُفرغ المتّسخ ثم يرسل `{entries:[], finished:true}` (رايةُ طيرانٍ مستقلة عن طابور الحفظ، و`beforeunload` يفحصهما). وورقة الجرد تجلب الروابط **مع فتح الجرد** وتعيد جلبها مع كل تحديثٍ تلقائي كل 30 ث ما دام رابطٌ `active` أو `finished` (المنهي ما زال يعدّل حتى يُرحَّل الجرد)، بنفس `refreshWithLocalEdits`؛ والدورة التلقائية **لا تلمس حالة busy** (فلا تُعطّل الخانة التي يكتب فيها المدير ولا تسحب تركيزها)، وتُتخطّى إن كان التركيز في حقلٍ داخل الورقة أو مرّ على آخر تعديلٍ محلي أقلّ من 5 ث أو دورةٌ في الطيران، ويُهمَل ردُّها إن بدأ حفظٌ أثناءها؛ ونافذة الرابط تبني نطاقها من **آخر لقطةٍ من الخادم** لا من أسطر الورقة الحيّة (الخادم يتحقّق من المحفوظ) وتشتقّ المعرّفات من `lineCountsByCategory` وحده. يحرسها `utils/stocktakeCountLinks.test.ts` و`e2e/stocktake-count-link.spec.ts` |
| `frontend_v2/components/inventory/CategoryPicker.tsx` | **غلافٌ رقيقٌ فوق `CategoryTreeSelect` (وضع `single`) — C2**: عقده الخارجي ثابتٌ (`value` · `onChange(id, name?)` · `className` · `disabled`) فيكسب كلُّ مستدعٍ (كرت المنتج · `ItemQuickEditModal` · `ItemQuickCreateModal`) بحثاً بالمسار الكامل وتصفّحاً وإنشاءً بموضعٍ صريح بلا لمس مواضعه. والوسيط الثاني في `onChange` هو اسم التصنيف **نفسه** (يُقرأ من قائمته المحمَّلة هنا؛ وإن أُنشئ داخل المنتقي يُعاد تحميلها ويُؤخذ آخر مقطعٍ من المسار) — وليس المسار. لا نموذجَ إضافةٍ محلّي ولا `style=` فيه، وزرُّ «إدارة التصنيفات» (شجرة الفاتورة) باقٍ ومخفيٌّ بلا `inventory.item.manage`. وقبل استقرار قائمته الأولى يعرض شكلاً معطَّلاً `<div class="ktra-input opacity-60">جارٍ التحميل…</div>` بدل المنتقي — تمريرُ `categories=[]` قبلها كان يُظهر «—» لمنتجٍ له تصنيف؛ وإن فشل الجلب عُرِض مكانه «تعذّر تحميل التصنيفات» وزرُّ «إعادة المحاولة» (يعود «جارٍ التحميل…» ثم المنتقي عند نجاحها) |
| `frontend_v2/components/ui/FileDropZone.tsx` | **منطقة رفع الصور الموحّدة**: اختيار + سحب وإفلات + لصق — لا `<input type="file">` للصور خارجها |
| `frontend_v2/utils/clipboardImage.ts` | سجلّ مناطق اللصق ومُوجِّهه (`resolvePasteZone`, `usePasteZone`, `usePasteImageUpload`) |
| `frontend_v2/utils/formatNumber.ts` | **كل عرض رقمي يمرّ من هنا** — ولا يُمرَّر به ما ليس عدداً: يعيد نصّاً فارغاً لِما لا يُحوَّل (رقمُ فاتورةٍ نصّيٌّ · `null`)، فيختفي ما أُريد عرضُه بلا رسالة. والرصيد المحاسبي عبر `formatBalanceWithSide` (بإشارة الأستاذ: مدين − دائن) و`formatPartyBalance` (بإشارة الطرف + `is_creditor` من الخادم): **المدين سالب والكلمة بجانبه** «-1,000 مدين»، والرقم في عزلٍ اتّجاهيّ U+2066…U+2069 كي لا يرسم RTL السالبَ في آخره |
| `frontend_v2/utils/purchaseReturnSplit.ts` | **تقسيم كمية مرتجع الفاتورة (PRET-M6b · PRET-M6b2)**: `toQty` (نصّ Decimal ← رقم بأربع منازل) و`splitReturnQuantity` (`notReceived = min(x, U)` تسويةٌ بلا حركة مخزون · `received = x − notReceived` يحتاج إخراجاً · وعند `returnMode='legacy_combined'` الكمية كلها `legacyOut` بلا تسوية) و`summarizeReturnSplit` لمعاينة محرّر مرتجع الشراء تحت الشبكة، مع `exceeds`/`invalid` قبل الإرسال — و**PRET-M6c** أضاف `purchaseReturnLabel` («مرتجع فاتورة» لـ`invoice` و«مرتجع قديم» لغيره) لشارة قائمة الفواتير — يحرسها `purchaseReturnSplit.test.ts` |
| `frontend_v2/components/sales/PurchaseReturnEditor.tsx` · `frontend_v2/utils/freePurchaseReturn.ts` · `frontend_v2/services/purchaseInvoiceApi.ts` (`PurchaseReturnCreatePayload`) · `frontend_v2/components/procurement/invoices/InvoiceList.tsx` (`InvoiceList`) | **PRET-FREE-RETURN-UI — الوضع الحرّ في محرّر مرتجع الشراء**: خانة «بلا فاتورة أصلية (مرتجع حرّ)» في الرأس (`data-testid="free-mode-toggle"`) تُفعَّل يدوياً أو من `?mode=free` (و`?invoice=` أولوية فيبقى غير حرّ؛ وكلاهما رابطٌ عميق يحرس `cameFromDeepLinkRef` فلا تُغلَب بمسودّةٍ محفوظة استعادةً تلقائية ولا شريط «استعادة»)، وتبديلها يمسح البنود والفاتورة الأصلية والمورد بعد `window.confirm` إن كان في البنود سطرٌ بمنتج أو `return_of_item`. في الوضع الحرّ يختفي حقل الفاتورة الأصلية وزرّ «اختيار البنود من الأصلية»، ويصير المورد `<select data-testid="free-supplier-select">` من `partners/lookup/?limit=500&partner_type=Supplier&supplier_scope=local`، ومنتقي المنتج يستبعد `is_service === true` مع إبقاء `HeldProductOption` في الوضعين (بالقائمة المفلترة في الوضع الحرّ) لسطرٍ محفوظ لا يظهر في القائمة، وفشل جلب الموردين أو المستودعات يُظهر رسالة إعادة المحاولة عبر «تحديث»، ولكل سطر عمود مستودع (المستودع الافتراضي افتراضاً من `inventoryApi.getWarehouses({active_only:"true"})`) وعمود أرقام تسلسلية يفتح `SerialEntryModal` (`mode="pick"` و`required`) للمتتبَّع وحده، مع حقل هيدر «نسبة الضريبة %» (`data-testid="free-vat-percent"`، 0–100 يُرفض محلياً) وملخّص «قبل الضريبة / الضريبة / الإجمالي» بـ`formatMoney` وملاحظة `data-testid="free-return-note"`؛ والتحقّق المحلي وبناء الحمولة `{original_invoice: null, supplier, return_date, reason, lines:[{product, quantity, unit_price, vat_percent, warehouse, serials?}]}` في `frontend_v2/utils/freePurchaseReturn.ts` (`summarizeFreeReturn` · `validateFreeReturnLines` · `buildFreeReturnLines` يحرسها `freePurchaseReturn.test.ts`)، والمسودّة تحمل `freeMode` و`vatPercent` و`warehouse` و`serials` (مسودّة قديمة بلا الحقلين تُستعاد غير حرّة). نقطة الدخول: زرّ «مرتجع حرّ جديد» بجوار «فاتورة جديدة» في `InvoiceList.tsx` يفتح `/purchase-returns?mode=free` في تبويب جديد ولا يظهر في قائمة الفواتير الدولية (`isInternational`). الوضع غير الحرّ بحمولته وسلوكه السابقين حرفياً؛ يحرسه `e2e/purchase-return-free-mode.spec.ts`. |
| `frontend_v2/components/sales/PurchaseReturnEditor.tsx` · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` · `frontend_v2/App.tsx` | **PRET-M6c — مدخل مرتجع الفاتورة من الفاتورة**: زرّ «مرتجع فاتورة» بعد «إرسالية جديدة» يظهر حين `utils/viewPermissions.ts` (`canCreateInvoiceReturn`) تقول: فاتورة محفوظة مرحّلة ليست مرتجعاً + `purchase.invoice.create` (صلاحية `create_return` خادمياً)، ويفتح `/purchase-returns?invoice=NN` في تبويبٍ جديد. المحرّر يقرأ `invoice` مرّةً واحدة (`useRef`) بعد وصول قائمة أول 200 (تُقرأ القائمة عبر `originalInvoicesRef` فلا يُلغي تغيّرُها — ردّ StrictMode الثاني مثلاً — طلبَ الجلب الجاري)، وفتحُه بـ`?invoice=` يسبق أيّ مسودةٍ محفوظة: `onRestoreDraft` (الاستعادة التلقائية للخطّاف وحدها) تخرج مبكراً ويُخفى شريط «استعادة» (`cameFromDeepLinkRef`، نمط `GoodsReceiptsPage.tsx`)، أمّا فتح مسودّةٍ يتيمة يدوياً فيمرّ عبر `applyDraft` بلا حارس (`onApplyDraft` في `DocumentDraftBanners`)؛ فإن لم تكن الفاتورة في القائمة جلبها `purchaseInvoiceApi.get` وأضافها خياراً (فيرثها المنتقي والمورّد) ويحفظه `deepLinkOptionRef` فيدمجه `load` في صدارة القائمة المجلوبة فلا يختفي عند «تحديث» ولا في سباق StrictMode، وغير المرحّلة/المرتجع/404 رسالةٌ بلا منتقٍ وبقيت الاختيار اليدوي. `case "purchase-return"` في `App.tsx` محروسٌ الآن بـ`canView` كالنمط المجاور. وشريط المرتجع في `InvoiceForm.tsx` انتقل إلى جسم المستند ليظهر في وضع العرض أيضاً، ويكتب لـ`returnMode='invoice'` الجملة المالية (يخفض ذمّة المورد بلا حركة مخزون)، ثم جملة الإخراج حسب الحالة: مرحَّل و`shipGoodsOnPost === true` ⇒ «عند ترحيله خرجت الكمية المستلمة الزائدة، إن وُجدت، تلقائياً بمرتجع إرسالية.» (تقول «إن وُجدت» لأن العلم يعني التخويل لا الإخراج الفعلي)؛ مرحَّل و`false` ⇒ «لم يُخرج بضاعةً عند ترحيله؛ الكمية المستلمة تخرج بمرتجع إرسالية منفصل.»؛ غير مرحَّل أو القيمة غير معروفة ⇒ «الكمية المستلمة تخرج بمرتجع إرسالية، أو عند الترحيل وفق إعداد «إخراج البضاعة عند ترحيل مرتجع الفاتورة».» وفق `return_goods_on_post` بحالاته الثلاث `ask`/`always`/`never` كما بنتها PRET-M6g1. ويبقى نصّ المسار القديم لـ`legacy_combined`. يحرسه `e2e/purchase-invoice-return-entry.spec.ts` |
| `frontend_v2/components/procurement/invoices/returnOnPostPrompt.tsx` · `frontend_v2/utils/purchaseReturnSplit.ts` (`returnReceivedPortion` · `returnShipPreconditions` · `returnShipSettingAllowsPrompt` · `returnShipPromptNeeded` · `resolveReturnShipOnPost` · `returnOnPostInvoiceFromDto` · `settingsReturnGoodsOnPost`) · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` · `frontend_v2/components/procurement/invoices/PurchaseInvoiceAccountingPanel.tsx` · `frontend_v2/services/purchaseInvoiceApi.ts` | **PRET-M6d — إخراج بضاعة مرتجع الفاتورة عند الترحيل** (مُحكَم في PRET-M6d-FOLLOWUP): السؤال يقع عند `post-to-accounting` لا عند الإنشاء (محرّر المرتجع لا يتغيّر)، مرآة `receiveOnPostPrompt`: `returnShipPreconditions` تحسم الشروط الرخيصة (مرتجع `invoice` له أصل، غير مرحّل، والإعداد «ask» أو غائب؛ `always`/`never`/فشل الجلب لا سؤال)، و`resolveReturnShipOnPost` (نواة بلا DOM، بغلافٍ في `returnOnPostPrompt.tsx` يربطها بالشبكة و`askReturnOnPost`) تجلب `returnable-lines/` حين الإعداد «ask» أو غائب فقط، ثم تحسب Y = مجموع `received` من `splitReturnQuantity` بعد جمع البنود المتكرّرة لنفس `return_of_item` وتقسيمها على U ذلك البند (بلا `return_of_item` أو بـ`legacy_combined` لا تدخل)، وتسأل «إخراج Y من المخزن الآن؟» ومربّعها افتراضه `ship_goods_on_post` المحفوظة. الشريط يحسب Y من الفاتورة المحفوظة عند الترحيل (`returnOnPostInvoiceFromDto` في `utils/purchaseReturnSplit.ts`) لا من حالة النموذج، ولا يجلبها إن كان الإعداد `always`/`never` أو فشل جلبه (`null`). كمية تتجاوز `returnable` لأيّ بند ⇒ لا سؤال ويرفض الخادم برسالته الحرفية. إلغاء النافذة يلغي الترحيل، والاختيار يُرسَل `ship_goods_on_post`؛ وفشل جلب الإعدادات (`settingsReturnGoodsOnPost` في `utils/purchaseReturnSplit.ts`) أو `returnable-lines` أو الفاتورة المحفوظة لا يحجب: ترحيلٌ بلا الحقل والخادم مرجع. حارس `useRef` يمنع الترحيل المزدوج في `handlePost` و`post` ويُرفع في `finally`، و`posting` يُرفع من لحظة الضغط فيُعطَّل زرّ الشريط (ويظهر «...ترحيل») طوال نافذتَي الاستلام والإخراج. الإعداد `return_goods_on_post` في `PurchaseSettingsDto`، واللوحة تخفي معاينة قيد الشراء للمرتجع (اتجاهها معاكس) وتستبدلها بسطر «يُحسب عند الترحيل»، وزرّها لا يشترط توازن المعاينة للمرتجع. يحرسه `e2e/purchase-return-ship-on-post.spec.ts` و`purchaseReturnSplit.test.ts` و`logistics/tests/test_purchase_return_item_link_m6d.py`؛ و`PurchaseInvoiceItemSerializer` (`logistics/serializers/invoices.py`) يسلسل `return_of_item` للقراءة فقط فيقرأه `returnOnPostInvoiceFromDto` من الـDTO |
| `frontend_v2/utils/purchaseReturnSplit.ts` (`ReturnGoodsOnPostSetting` · `normalizeReturnGoodsOnPost`) · `frontend_v2/components/procurement/PurchaseSettingsPage.tsx` · `frontend_v2/e2e/purchase-settings-return-goods.spec.ts` | **PRET-M6g1-RETURN-GOODS-SETTING — إعداد إخراج البضاعة عند ترحيل مرتجع الفاتورة**: قسم `return-goods-on-post` في شاشة إعدادات الشراء مباشرةً بعد `receive-on-post` («إخراج البضاعة عند ترحيل مرتجع الفاتورة» بأيقونة `PackageMinus`) يعرض ثلاث حالات من `RETURN_GOODS_ON_POST_OPTIONS` بنوع `ReturnGoodsOnPostSetting`: `ask` («اسأل عند الترحيل (الافتراضي)») و`always` («أخرِج دائماً») و`never` («لا تُخرج أبداً»)؛ `load` يقرأ `return_goods_on_post` عبر `normalizeReturnGoodsOnPost` (الحرفية الثلاثة تمرّ، وغيرها — الغائب و`null` والمجهول وحالة الأحرف المختلفة — «ask») و`handleSave` يرسله في PATCH مع بقية الإعدادات. يحرسه `purchaseReturnSplit.test.ts` و`e2e/purchase-settings-return-goods.spec.ts`. |
| `frontend_v2/components/procurement/receipts/GoodsReturnModal.tsx` · `frontend_v2/utils/goodsReturnDraft.ts` · `frontend_v2/services/goodsReturnsApi.ts` · `frontend_v2/components/procurement/receipts/GoodsReceiptsPage.tsx` | **PRET-M6e1-GRR-FROM-RECEIPT — «مرتجع إرسالية» من شاشة عرض الإرسالية**: خدمة `goodsReturnsApi` (`create` · `list` · `get` · `post` · `voidReturn` · `deleteDraft`) بأنواع `GoodsReturnListDto`/`GoodsReturnLineDto`/`GoodsReturnDto`/`GoodsReturnCreatePayload`، وأُضيف `returned_quantity` و`returnable_quantity` إلى `GoodsReceiptLineDto` (`goodsReceiptsApi.ts`)؛ وعمودا «مرتجع إرسالياً» و«قابل للإرجاع» في جدول العرض للقراءة فقط، وزرّ «مرتجع إرسالية» في رأس العرض قبل «إغلاق» يظهر حين `usePermissions().can("purchase.goods_return.create")` ويوجد سطرٌ `returnable_quantity > 0` دون اشتراط `allowEdit`. النافذة تأخذ الإرسالية المعروضة ولا تجلبها ثانية، وتجلب المستودعات النشطة وحدها (`inventoryApi.getWarehouses` بـ`active_only`)، وتعرض سطراً لكل بند `returnable > 0` بكمية افتراضية = القابل للإرجاع (حقل `step="0.0001"` والكمية نصّ كما يكتبها المستخدم، والكمية المتجاوزة للقابل للإرجاع تُرفض بتحقّق محلي قبل الإرسال) ومستودع افتراضي = مستودع السطر إن كان نشطاً وإلا `is_default` وإلا الأول، مع تاريخ إلزامي (`todayIso`) عبر `KitDateInput` (معطّل أثناء الحفظ؛ الفارغ يُرفض محلياً بـ«التاريخ مطلوب.» قبل أي طلب) وملاحظات اختيارية معطّلة أثناء الحفظ؛ وفشل جلب المستودعات يعرض شريط الخطأ وزرّ «إعادة المحاولة» بدل رسالتَي الفراغ وزرّا الحفظ معطّلان، وEsc/حصر التركيز عبر `useDialogFocusTrap`، وزرّ الإغلاق X معطّل أثناء الحفظ كزرّ «إلغاء» وEsc. «حفظ وترحيل» (`post: true`) يظهر فقط بصلاحية `purchase.goods_return.post`، و«حفظ كمسودة» (`post: false`) دائماً؛ الجسم `{ receipt, return_date, notes?, post, lines: [{ receipt_line, quantity: "<نص بأربع منازل>", warehouse }] }` بلا `invoice` ولا `serials` (تُحذف الملاحظات الفارغة)، والخطأ الخادمي (`error`/`detail`) يُعرض حرفياً عبر `humanizeThrown` والنافذة تبقى مفتوحة بقيمها، والنجاح يعرض toast برقم `return_number` ثم يعيد تحميل الإرسالية المعروضة. منطق البناء والتحقّق والجسم في `goodsReturnDraft.ts` (`buildGoodsReturnRows` · `validateGoodsReturnRows` · `buildGoodsReturnPayload`) يحرسه `goodsReturnDraft.test.ts`، ويمنع `useRef` الإرسال المزدوج. واجهة فقط بلا تغيير backend؛ يحرسه `e2e/goods-return-from-receipt.spec.ts` |
| `frontend_v2/components/procurement/receipts/GoodsReturnsPage.tsx` · `frontend_v2/utils/viewPermissions.ts` (`goodsReturnActions`) · `frontend_v2/App.tsx` · `frontend_v2/components/Sidebar.tsx` · `frontend_v2/components/layout/Breadcrumb.tsx` | **PRET-M6e2-GRR-LIST — قائمة مرتجعات الإرسالية وعرض المرتجع بأفعاله**: مفتاح `goods-returns` بمسار `/goods-returns` وصلاحية `purchase.invoice.view` (وقالب مكتب المحاسبة يخفيه في `GOODS_MOVEMENT_HIDDEN_VIEWS`) ورابط «مرتجعات الإرسالية» في الشريط الجانبي وتسميته في Breadcrumb؛ الصفحة `GoodsReturnsPage.tsx` (`lazyPage`) تعرض `goodsReturnsApi.list` عبر `CommercialDocumentsList` (أعمدة الرقم والتاريخ والحالة والإرسالية والفاتورة والمورد وعدد البنود والكمية بـ`formatQuantity` و`formatDateLocalized`، وعلامة «آلي» حين `auto_created_by`، وفلتر الحالة الخادميّ `status`، وبحث محلي بالرقم/الإرسالية/الفاتورة/المورد، وزرّ «مرتجع من إرسالية» ينقل إلى `purchase-receipts` ومخفيّ بلا `purchase.goods_return.create`)؛ والرابط العميق `/goods-returns/<id>` يعرض الرأس (الرقم والحالة والتاريخ والإرسالية والفاتورة والمورد والملاحظات وعلامة «آلي — يُدار من مستنده الأصلي») وجدول الأسطر (المنتج والمستودع والكمية والأرقام التسلسلية) وأفعاله من `goodsReturnActions` وحدها: «ترحيل» و«حذف المسودة» و«إلغاء المرتجع» (بتأكيدٍ يذكر عودة الكميات للمخزن، وللمرحّل اليدوي وحده) و«مشاركة» بـ`ShareDocumentModal` (`docType="goods_return"` وتحذير المسودّة)، مع تعطيل كل الأزرار أثناء العمل وحارس `useRef` ضد الإرسال المزدوج وعرض خطأ الخادم (`error`/`detail`) حرفياً عبر `humanizeThrown`؛ يحرسه `viewPermissions.test.ts` و`e2e/goods-returns-list.spec.ts`. |
| `frontend_v2/components/procurement/invoices/PurchaseReturnSettlementPanel.tsx` · `frontend_v2/utils/purchaseReturnSettlement.ts` · `frontend_v2/utils/partySurplus.ts` · `frontend_v2/components/sales/SalesCustomerPaymentsPage.tsx` · `frontend_v2/services/salesApi.ts` · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` | **PRET-M6f-SETTLEMENT-PANEL — لوحة تسوية مرتجع الفاتورة**: `PurchaseReturnSettlementPanel` تُركَّب في `InvoiceForm` مكان `paymentsSection` فقط للمرتجع المحفوظ المرحّل بوضع `return_mode='invoice'`؛ تجلب `return-allocation-targets/` وتعرض أرقام التسوية وحالتها (`settlementStatusLabel`/`settlementStatusTone`) وجدول التخصيصات مع «فكّ» (تأكيد عبر `useConfirm` ثم `deallocate-return`) وقسم التخصيص على فاتورة أخرى حين `open_balance > 0` و`targets` وبصلاحية `purchase.payment.create` (حقل مبلغ افتراضيه `defaultAllocationAmount` وخطؤه `allocationAmountError` بالسنتات عبر `cents` المصدَّرة فيرفض ما يقرّبه الخادم إلى 0.00 ثم `allocate-return`) وزرّ «استرداد» حين `open_balance > 0` و`partnerId > 0` وبصلاحية `sales.payment.create` يفتح `NewPaymentModal` بـ`refundMode="receipt"` و`lockPartner` و`refundFocus={{ source: "purchase_return", id }}`؛ الردّ يستبدل الحالة كاملة، و400 يُعرض نصّ `error` حرفياً في toast بلا تغيير الحالة، وحارس `useRef` يمنع الضغط المزدوج. `onChanged` اختياري يُستدعى بعد نجاح allocate/deallocate/حفظ الاسترداد، و`InvoiceForm` يمرّر `reloadInvoice` فتتحدّث ترويسة الفاتورة بلا إعادة تركيب اللوحة؛ الدوّار/نصّ التحميل (`role="status"`) لا يظهر إلا حين لا بيانات بعد، وإعادة التحميل تُبقي البيانات السابقة والأزرار معطّلة بـ`busy || loading`. `SurplusSource` في `partySurplus.ts` يكسب `"purchase_return"` (ويستعمله `refund_sources` في `salesApi.ts`)؛ و`NewPaymentModal` يقبل `refundFocus` فيختار المصدر المطابق وحده عند أول تعبئة بعملته ومبلغ `unallocated`، وبلا `refundFocus` يبقى السلوك القائم. يحرسه `purchaseReturnSettlement.test.ts` و`partySurplus.test.ts` و`e2e/purchase-return-settlement.spec.ts`. |
| `frontend_v2/utils/purchaseInvoiceReturnSummary.ts` (`purchaseInvoiceReturnSummary`) · `frontend_v2/types/purchaseInvoice.ts` (`PurchaseInvoiceDto`) · `frontend_v2/types/invoice.ts` (`Invoice`) · `frontend_v2/utils/mapPurchaseInvoiceDto.ts` · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` · `frontend_v2/e2e/purchase-invoice-return-summary.spec.ts` | **PRET-M6f2-ORIGINAL-SUMMARY — ملخّص المرتجعات على فاتورة الشراء الأصلية**: الدالة الخالصة تجمع `returnsTotal` و`netPayable` و`amountPaid` و`returnsAllocated` و`remainingBalance` و`dueFromSupplier` و`refundedTotal`، و`cents` فيها يحكم `paid = max(amountPaid − returnsAllocated, 0)` والمقارنات (`dueFromSupplier` · `refunded` · `showRemaining`) لا كل القيم؛ تعيد `null` على المرتجع أو حين لا مرتجعات، وإلا `{ returns, net, paid, dueFromSupplier, refunded, showRemaining }` حيث تُصفَّر `dueFromSupplier` و`refunded` دون الأغورة و`showRemaining = cents(remainingBalance) > 0 || dueCents === 0`؛ والحقول الخمسة الاختيارية النصّية (`?: string`) في `PurchaseInvoiceDto` يملأ المُطابِق منها في `Invoice`: `returnsTotal` · `netPayable` · `returnsAllocated` · `dueFromSupplier` · `refundedTotal`؛ و`InvoiceForm` في الفرع غير الاستيرادي (`importPayment` غائب) يعرض في قائمة المجاميع «المستحق للمورد» بلا emphasis ثم «المرتجعات» ثم «المُسترد من المورد» حين `returnSummary.refunded > 0` ثم «الصافي» emphasis، و«المدفوع المرحّل» بـ`paid`، ويعرض «المتبقي للدفع» بقيمته (`settlement.remainingAfterIntent`) ما دام `showRemaining` — فلا يختفي إلا حين المتبقي صفر ومستحق من المورد موجب — ويليه «مستحق من المورد» حين `dueFromSupplier > 0` مباشرةً؛ وفي `metrics` يضيف «المرتجعات» ويستعمل `paid` ويعرض «المتبقي للدفع» ثم «مستحق من المورد» بالقاعدة نفسها، بلا أي تغيير حين `returnSummary` فارغ. يحرسه `purchaseInvoiceReturnSummary.test.ts` و`e2e/purchase-invoice-return-summary.spec.ts`. |
| `frontend_v2/utils/purchaseReturnSettlement.ts` (`openReturnCredits` · `fillReturnAllocations`) · `frontend_v2/components/procurement/invoices/PurchaseReturnCreditBanner.tsx` (`PurchaseReturnCreditBanner`) · `frontend_v2/utils/mapPurchaseInvoiceDto.ts` (`mapPurchaseInvoiceDtoToInvoice`) · `frontend_v2/types/invoice.ts` (`Invoice.currencyCode`) · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` · `frontend_v2/e2e/purchase-invoice-return-credit-banner.spec.ts` | **PRET-M6g2-RETURN-CREDIT-BANNER — شريط «رصيد مرتجعات مفتوح للمورد» على فاتورة الشراء (نمط Xero)**: `openReturnCredits` يُبقي صفوف `purchase_return` المفتوحة (`cents(unallocated) > 0`) بعملة الفاتورة (`currency_code` الغائب كـILS) بترتيب الخادم ويجمع `unallocated` بالأغورات، و`fillReturnAllocations` يوزّع متبقّي الفاتورة بترتيبها نصّاً بخانتين؛ وعملة الفاتورة تأتي من `currencyCode` الذي يملؤه `mapPurchaseInvoiceDtoToInvoice` من `currency_code` الحقيقي في DTO (لا من `currency` المطويّ إلى USD/ILS)؛ والمكوّن يُركَّب في `InvoiceForm` بعد `{returnBanner}` لغير المرتجع والاستيرادي حين `supplierId > 0` فيعرض الرصيد على أي عملة، و`fxSupported` = عملة الأساس أو `USD` بسعر صرف `1` يحجب زرّ «خصّص على هذه الفاتورة» وجملة «التخصيص على فاتورةٍ بعملة أجنبية غير مدعوم بعد.» وحدهما لا تركيب الشريط، يجلب `partners/{id}/surplus/` بحارس تسلسل (لا طلب ولا شريط إذا `partnerId <= 0`، ولا شريط بفشل الجلب)، ويعرض المبلغ وعدد المرتجعات وجملة حسب الحالة: مسودة بجملة «بعد ترحيلها» بلا زرّ، أو مرحّلة مسدَّدة، أو عملة أجنبية غير مدعومة، أو زرّ «خصّص على هذه الفاتورة» بصلاحية `purchase.payment.create` يفتح التخصيص اليدوي داخل الشريط مع `allocationAmountError` قبل الإرسال و`allocate-return` وتعطيل الأزرار أثناء الطلب وtoast بالنجاح أو بنصّ الخادم عبر `humanizeThrown` ثم إعادة جلب الفائض وانتظار `onChanged` (`await onChanged()`) قبل تحرير `busy`؛ وe2e يُطابق الخادم فيسقط صفوف الفائض الصفرية ويرفض `allocate-return` بنصوص الخادم وترتيبها بلا قصّ، ويغطّي عملة EUR ورفض المتبقّي بعد التحميل؛ يحرسه `purchaseReturnSettlement.test.ts` و`e2e/purchase-invoice-return-credit-banner.spec.ts`. |
| `frontend_v2/e2e/purchase-return-journey.spec.ts` · `frontend_v2/components/procurement/invoices/InvoiceForm.tsx` · `frontend_v2/e2e/purchase-invoice-return-credit-banner.spec.ts` · `frontend_v2/e2e/purchase-invoice-return-summary.spec.ts` · `frontend_v2/utils/purchaseInvoiceReturnSummary.test.ts` · `frontend_v2/components/procurement/PurchaseSettingsPage.tsx` · `frontend_v2/e2e/purchase-settings-return-goods.spec.ts` | **PRET-M6g3-JOURNEY-E2E — رحلة الحالتين 1 و4 من مصفوفة §4**: `e2e/purchase-return-journey.spec.ts` يبنى على stub ذي حالة في الذاكرة لكل اختبار (الأصلية 100 × 4 بضريبة 16% وإجمالي 464 مرحّلة ومدفوعة، والمرتجع المنشأ، والإعدادات، والـGRR التلقائي؛ طلب كتابة غير متوقّع ⇒ 405 وGET API غير متوقّع ⇒ 404) ويمشي رحلة واحدة لكل حالة: من زرّ «مرتجع فاتورة» على الأصلية إلى المحرّر بالرابط العميق `?invoice=`، والمنتقي يُظهر Q/R/C/U، والمعاينة، ثم حفظ واحد بكمية 2، ثم الترحيل؛ فالحالة 1 (مستلم 2 من 4) يزيد فيها عدّاد `returnable-lines` قبل الإرسال (فالفحص جرى فعلاً) بلا سؤال إخراج وجسم `post-to-accounting` بلا `ship_goods_on_post` وشريطها المرحّل يقول «… الزائدة، إن وُجدت، …»، والحالة 4 (مستلم 4 من 4 والإعداد `ask`) بسؤال «إخراج 2 من المخزن الآن؟» وجسم `{ ship_goods_on_post: true }` ومرتجع مرحّل وGRR تلقائي `auto_created_by` يُرى في قائمة `/goods-returns` بشارة «آلي» (مسار الـstub لا بقيد خادم حقيقي)، والعودة للأصلية تُظهر المرتجعات 232 والصافي 232 والمدفوع 464 و«مستحق من المورد» 232؛ ولقطات `m6g3-case*` (منها `m6g3-case4-4-grr-list.png`) في `e2e/purchase-return-split-shots/`. و`InvoiceForm.tsx` يضبط `currencyCode` إلى العملة الجديدة في معالج تغيير العملة فيختفي شريط رصيد المرتجعات عند تحويل مسودّة ILS إلى USD (`e2e/purchase-invoice-return-credit-banner.spec.ts` يغطّيه). ونُتِف الـstubs: شريط الرصيد يردّ بنصّ الخادم الحرفي للمبلغ غير العددي («مبلغ التخصيص يجب أن يكون رقماً صالحاً.») ويرفض سعر الصرف ≠ 1 بـ«التخصيص لفاتورةٍ بعملة أجنبية غير مدعوم بعد.» في ترتيب فحوص `allocate_purchase_return`؛ و`purchase-invoice-return-summary.spec.ts` اختبار «المُسترد من المورد» بـ`due_from_supplier: '0.00'` يؤكّد غياب «مستحق من المورد» و«المتبقي للدفع» 0 (وكذلك `purchaseInvoiceReturnSummary.test.ts` ب`dueFromSupplier: 0`)؛ و`PurchaseSettingsPage.tsx` حُذف `disabled={loading}` الميّت من أزرار قسم `return-goods-on-post` الثلاثة؛ و`purchase-settings-return-goods.spec.ts` اختبار غياب الإعداد يؤكّد خدمة GET (عدّاد ≥ 1) ولا لافتة خطأ. واجهة فقط بلا تغيير backend؛ يحرسه `purchase-return-journey.spec.ts` وسائر الملفات المذكورة. |
| `frontend_v2/utils/documentTypeLabels.ts` (#214-ب) | **تسميةُ نوع المستند وحركةِ المخزون — قاعدةٌ واحدةٌ لا ثلاثُ نسخ**: مرتجعُ البيع يكتب `movement_type="RETURN_IN"` (صحيح) و`reference_type="SALE"` كالبيعة تماماً — لأنّه فعلاً صفُّ `SalesInvoice` بنوعٍ آخر. وثلاثةُ مواضعَ (كرتُ الصنف · حركاتُ المخزون · ملفُّ الطرف) كانت تشتقّ التسميةَ من **المرجع** لا من **نوع الحركة** فتكتب «مبيعات» على ما هو مرتجع. البياناتُ لم تكن خاطئةً قطّ والعرضُ وحدَه كان يكذب ⇒ **لا هجرةَ ولا لمسَ صفٍّ تاريخيّ**، وكلُّ مرتجعٍ قديمٍ يُقرأ صحيحاً فورَ التصحيح. يحرسها `documentTypeLabels.test.ts` |
| `frontend_v2/utils/terms.ts` | **ISSUE #82 — المعجم**: `resolveTerm` (نقطة القراءة الصرفة) — مصدر الحقيقة `terms` في حمولة `/api/permissions/me/`؛ `usePermissions().term(key)` الغلاف التفاعلي |
| `frontend_v2/components/accounting/RevenueVouchersPage.tsx` · `frontend_v2/utils/revenueVoucherEntryPreview.ts` | **سندات الإيراد (issue #80 خادمياً، والشاشة من بلاغ المالك)**: النقاط الثلاث (`revenue-vouchers/` قائمةً وإنشاءً و`unpost/`) بُنيت في الخادم منذ #80 وبقيت **بلا مستدعٍ واحد** — فكان سند الإيراد يُكتب من شاشة الترميز الدفعي وحدها ثم لا يظهر في أي قائمة ولا يُتراجَع عنه إلا من دفتر اليومية. الشاشة مرآةٌ متعمَّدة لـ`ExpenseVouchersPage`، ومعاينة القيد **مقلوبة الاتجاه** (الصندوق مدين وحساب الإيراد دائن) — يحرسها `revenueVoucherEntryPreview.test.ts` |
| `frontend_v2/utils/creditDebitNote.ts` | **الإشعار المدين/الدائن لأيّ طرف** (`components/accounting/CreditDebitNotesPage.tsx`، مسار `/accounting/credit-debit-notes`، والقديم `/sales/credit-debit-notes` يحوِّل بمعاملاته): `noteBalanceDelta` أثرُ الإشعار على `open_balance` (للعميل موجبه «عليه»، وللدائن «له» — فالمدين يرفع الأول ويخفض الثاني) يُرسل `proposed_total` لمعاينة «بعد»، و`partyBalancePhrase` «عليه/له/مسدَّد» بلغة الطرف لا بإشارة، و`noteExplanation` سطر «هذا الإشعار سيجعل X مديناً/دائناً لنا بمبلغ Y». الباب من بطاقة الطرف وقائمة زر اليمين (`partnerActions.ts` — `credit-debit-note`) بـ`?action=new&partner_id=`، و`?note_id=` يفتح إشعاراً بعينه (رابط المستند إلى إشعاره) |
| `frontend_v2/components/shared/NoteAllocationModal.tsx` · `frontend_v2/utils/voucherAllocation.ts` (`noteTargetDocs` · `noteAllocationRows`) | **توزيع الإشعار المسوّي كالسند**: نافذة `VoucherAllocationModal` نفسها بمصدرٍ آخر (`onSubmitRows` · `sourceNoun`) وفوقها توزيعاته القائمة مع «فكّ». يفتحها «توزيع» في شاشة الإشعارات، وكرتُ الطرف: قائمةُ «على الحساب» فيه سنداتٌ وإشعاراتٌ معاً بعمود «المصدر» (`PartnerProfilePage.tsx` — `openOnAccountRow`) |
| `frontend_v2/components/shared/PostedTextDialog.tsx` · `frontend_v2/services/postedTextApi.ts` | **نصوص المستند المرحَّل** (`core/posted_text.py`): `PostedTextFields` داخل المحرّر (سبب الإشعار، ملاحظة فاتورة البيع، ملاحظة فاتورة الشراء ورقم فاتورة المورد) بزرّ «حفظ الملاحظة» وباقي الحقول مقفلة، و`PostedTextDialog` لصفوف القوائم بلا محرّر (سند الصرف، سند القبض، دفعة التخليص ودفعة الوكيل في ملف الاستيراد). `savePostedText` مسارُ كلّ نوعٍ في موضعٍ واحد |
| `frontend_v2/utils/partySurplus.ts` | **استرداد الفائض نقداً**: `NewPaymentModal` بـ`refundMode` («سند قبض (استرداد)» للدائن، «سند صرف (ردّ فائض)» للعميل) يعرض فائض الطرف (`partners/{id}/surplus/`) أعلاه ويختار ما يُطفئه السند منه — ملءٌ من الأقدم، والمصدر بعملةٍ أخرى معطَّل، و`refundPicksError` يرفض قبل الإرسال. سطر القيد يسمّي الطرف بدوره (`voucherEntryPreview.ts` — `partnerRole`). و`bucketItemPath`: رابط كل مستندٍ تحت خانتَي «دفعات/فائض تحت الحساب» في كرت الدائن (`PartnerProfilePage.tsx`) — السند والإشعار بشاشتيهما، والمستحقّ بتبويبه في ملف شحنته؛ وبجانب السند والإشعار زرّ «توزيع» يفتح نافذته. و`splitOriginText`/`splitOriginSource`/`splitOriginPath`: أصل سند «الزيادة» (`split_origin`) نصّاً بمبالغ `formatMoney` ورابطاً للدفعة الأصلية — تحت بيانه في الكشف، وشارةً في الكرت وقائمة سندات الصرف؛ ومجموعةُ المستحق الأصلي سطرها «فُصلت إلى سند» من `withStatementLinkSublines` (`info_kind: "split"`)، وسطور تفاصيل الحركة `{text, amount}` تُنسَّق بـ`statementDetailText` (`entityLinks.ts`) |
| `frontend_v2/utils/codingSavedVouchers.ts` | **سِجلُّ ما حُفظ في جلسة الترميز (بلاغ المالك: «ما ببيّنو بنفس الصفحة»)**: `handleSave` يمسح الصفوف الناجحة من الشبكة ويكتفي بإشعارٍ عابر، فلا أثر على الشاشة لما حُفظ — لا رقمُ سند، ولا تحقّقٌ من أن الحساب المُقترَح هو المقصود، ولا تراجعٌ إلا بمغادرة الشاشة. **مسحُ الصفّ الناجح يبقى** (الشبكة قائمةُ عملٍ لِما لم يُحفظ، وبقاؤه فيها يدعو لحفظه مرّتين)، والسِجلّ يجاورها. `buildSavedVouchers` تأخذ الاتجاه من الردّ **وإلا من الصفّ المُرسَل** — `direction` اختياريّ في `VoucherBatchSaveRowResult` والاتكال عليه وحده يعني استدعاء نقطة المصروف على سند إيراد. السطرُ المتراجَع عنه يُشطب ولا يُحذف: اختفاؤه يُنسي المستخدمَ فعلَه فيعيد ترميزه |
| `frontend_v2/utils/voucherAccountEntryMode.ts` | مرآة `TenantSettings.voucher_account_entry_mode` — نقطةُ قراءةٍ واحدة تستهلكها شاشتا السندين لإخفاء خانة «أو اسم جديد» في وضع `linked`. تفشل **مفتوحةً** (غياب القيمة = `free`) عكسَ `moduleAllowsView`: الحارس الحقيقي خادميّ وهذا إخفاءُ حقل |
| `frontend_v2/utils/shellManifest.ts` | **ISSUE #83 — بيان الشريط**: نقطة القراءة الصرفة فوق `shell` في حمولة `/api/permissions/me/` — `filterShellGroups`/`resolveManifestView` تُقصيان ما يرفضه القناع الحيّ (`viewPermissions.ts`) أو ترخيص وحدة أو شاشةً لم تُبنَ بعد (`unbuilt_views`)؛ `buildShellSections` تضيف فوقها الصلاحية (`visibleLinks`/`permForView`) فتُعيد أقسام الشريط الجاهزة للرسم — دالّةٌ صرفة بلا React يستهلكها `Sidebar.tsx`؛ `resolveShellFirstAction` يخدم شريط الإجراءات وقائمة الفأرة اليمنى. `null` لـ`general` — لا تغيير |
| `frontend_v2/utils/paymentRate.ts` (`isBaseCurrency` · `validateRate` · `rateForPayload` · `defaultCurrency`) · `frontend_v2/components/shared/ExchangeRateField.tsx` | **سعر الصرف في كل دفعة بغير الشيكل — قاعدة المالك: يكتبه المستخدم، لا افتراضي 1 ولا سعرٌ لم يره**. الحقل يبدأ **فارغاً** ولا يظهر أصلاً للشيكل (لا حقل ولا نقرة ولا تحقّق جديد)؛ `validateRate` ترفض الفارغ وغير الرقم و≤0 و**1**؛ `rateForPayload` تحذف المفتاح للأساسية. زرّ «آخر سعر X — استعمله» من `accountingApi.getExchangeRate` (404 = لا زرّ) وأزرار `suggestions` («سعر الفاتورة X») تملأ الخانة فقط. **عقد الشاشة الأمّ: تُفرِّغ القيمة عند تغيير العملة** (المكوّن لا يفعلها سحراً). تستعمله: سندا القبض/الصرف (`SalesCustomerPaymentsPage.tsx` · `NewSupplierPaymentModal.tsx`)، المصروف/الإيراد، العربون (`SalesOrdersPage.tsx`)، الدفع/التحصيل من الفاتورة (`InvoiceForm.tsx` · `SalesInvoiceEditor.tsx` عبر خانة `rateField` في `DocumentPaymentPanel`)، سعر الفاتورة نفسها في المحرّرين، دفعات التخليص والنقل من الصندوق (`ImportDocumentScreen.tsx`)، تحويل الشيك الأجنبي بلا سند (`AccountingChequesPage.tsx`، اختياريٌّ لأن الحركة قد لا تُرحِّل قيداً)، والتحويل بين الصناديق (`CashTransferModal.tsx` بـ`validateRate`). الترميز الدفعي (`DocumentCodingPage.tsx`) بالعملة الأساسية صراحةً بلا `exchange_rate`. وفي نافذة التوزيع (`VoucherAllocationModal.tsx`) حقل «المبلغ بعملة الفاتورة» لصفوف الزوج غير الأساسي/المتطابق فقط (`needsInvoiceCurrencyAmount` في `utils/voucherAllocation.ts`). يحرسها `paymentRate.test.ts` |
| `frontend_v2/utils/customerApproval.ts` (`customerApprovalBadge` · `needsApprovalWarning` · `approvalWarningReason` · `customerApprovalTooltip` · `pickCustomerApproval`) · `frontend_v2/components/shared/CustomerApprovalBadge.tsx` | **موافقة الزبون (T3)**: شارة بانتظار/وافق/اعترض (لا شيء لـ`not_required`) في `SalesInvoicesPage.tsx` (عمود) و`SalesInvoiceEditor.tsx` (شريط الحالة وترويسة وضع العرض) و`SalesCustomerPaymentsPage.tsx` (عمود) و`DeliveryNotesPage.tsx` (عمود، شارة فقط). `needsApprovalWarning` (بانتظار/اعتراض) تقود سؤال التأكيد قبل «ترحيل»/«حفظ وترحيل»/التحصيل مع الترحيل في المحرّر وقبل «ترحيل» في صفحة السندات؛ رفض الخادم (إعداد `customer_approval_post_policy` = منع) يظهر برسالته العربية في خطأ الشاشة. الإعداد في `SalesSettingsPage.tsx`. يحرسها `customerApproval.test.ts` |
| `frontend_v2/utils/formatDate.ts` | التواريخ — لا `toLocaleDateString` بلغة عربية |
| `frontend_v2/components/layout/PinnedPageNotes.tsx` · `frontend_v2/hooks/usePageNotes.ts` · `frontend_v2/utils/pinnedPageNotes.ts` | **«تثبيت على الصفحة»**: ملاحظة صفحةٍ مثبّتة (`CustomerNote.is_pinned`) تظهر تلقائياً بشريطٍ أصفر أعلى `<main>` لكل مستخدمي الشركة. `AppLayout` يجلب **طلباً واحداً** (`usePageNotes(pageKey)` ← `listPageNotes`) ويشتقّ منه المثبّت غير المنجز للشريط وعدّاد المفتوح على زر `NotebookPen`؛ مفتاح الصفحة المسار وحده (`pageNotePathname` في `utils/entityLinks.ts`) فلا يتغيّر بتبديل تبويب أو فلتر. الطيّ يُحفظ لكل مستخدم ولكل مسار في `localStorage` (`ktra.pinnedNotes.collapsed.<userId>.<pathname>`، كل وصولٍ في try/catch). فشل الجلب لا يحجب الصفحة (تحذيرٌ واحد وشريطٌ غائب). التثبيت والفكّ من `CustomerNotesTab` (نافذة الصفحة، `onChanged` يحدّث الشريط) — لا مسار تثبيت آخر. حارسه `e2e/pinned-page-notes.spec.ts` (يدوي) و`utils/pinnedPageNotes.test.ts` |
| `frontend_v2/services/tenantSettingsApi.ts` | مصدر مشترك لإعدادات الشركة (نافذة 60ث) |
| `frontend_v2/utils/memberRoles.ts` · `frontend_v2/components/UserManagement.tsx` | **قائمةُ مستخدمي الشركة — مصدرٌ واحدٌ للجميع (بلاغ المالك)**: `App.tsx` كان يتفرّع على `isSuperAdmin` فيقرأ له مرآةَ `users` في bridge (`GLOBAL_COLLECTIONS` ⇒ بلا فلترة شركة، حسابات المنصة كلُّها) ويقرأ لغيره أعضاءَ الشركة — عرضان مختلفان جذرياً وكلاهما خاطئ. صار المصدرُ `loadCompanyMemberUsers(currentCompany.TenantID)` ما دامت هناك شركةٌ نشطة، والرؤيةُ العابرةُ للشركات مكانُها `superadmin/PlatformCompanyPanel` وحدَها. و`utils/memberRoles.ts` مصدرُ **التصنيف والتحويل** (والتسميةُ تُشتقّ فيه من `utils/userRoleLabel.ts` لا تُنسَخ عنه — 212-P1، ويحرس المصدرَ الواحدَ `core/tests/test_header_role_label.py`): الدورُ يمرّ **كما يعيده الخادم** (كان يُسحق إلى `manager`/`employee` فلا يطابق فلترُ «مشتريات» شيئاً أبداً، ولا وجود لدور `employee` في `UserCompanyMembership.ROLE_CHOICES` أصلاً)، و`isEmployeeMember` = «ليس مديراً» هي ما تستهلكه `Reports`/`EmployeeNotes`/`EmployeePointsManagement`/`AttendanceManagement` — كانت تفلتر `role === 'employee'` فكانت لتُفرغ بمجرّد مرور الدور الحقيقي. و`ROLE_LABELS` في `CompanyManagementModal` و«الدور» في `EditUserModal` مشتقّتان من `ASSIGNABLE_MEMBER_ROLES` (قائمةُ الإسناد ستٌّ وقائمةُ العرض تسعٌ: `legal_accountant` يرفضه الخادم من هذا الباب، و`ess`/`field_staff` يُمنحان من وحدتيهما) — وفلترُ الشاشة وعمودُها يقرآن قائمةَ العرض الواسعة لأنّهما قراءةٌ لا إسناد. و**`EditUserModal` يكتب مرآةَ `users` في bridge لا العضويّةَ**، فتعديلُ الاسم أو الدور منه لا يغيّر صفَّ العضويّة ولا ما تعرضه الشاشة؛ بابُ الدور الحقيقيُّ `members/change-role/` عبر «الصلاحيات والأدوار» و`CompanyManagementModal`. ما لا تحمله العضويةُ **لا يُختلق**: `employmentStatus` لا مصدرَ له في الخادم فرُفع عمودُه وفلترُه، و`isApproved` من `is_active` |
| `frontend_v2/components/legacy/firestoreService.ts` | الجسر القديم — **يُستورَد ديناميكياً** لا ثابتاً |
| `frontend_v2/components/shared/ActiveStatusControls.tsx` · `frontend_v2/utils/partnerActiveStatus.ts` · `frontend_v2/hooks/usePartnerActive.ts` | **«نشط / غير نشط» للأطراف وللمنتجات — المكوّنات عامّة بلا نصّ خاصّ بأيٍّ منهما**: `ActiveStatusFilter` (نشط · غير نشط · الكل) و`InactiveBadge` و`InactiveBanner` (شريط بزر «تنشيط»). `SupplierManagement` و`SalesCustomersPage` يرسلان `status` للخادم، ويُعتّمان الصفّ (`KitDenseTable` `rowClassName`) ويعرضان «إيقاف/تنشيط» في صفّه؛ وللموردين إيقاف/تنشيط جماعي على اختيارهم القائم (`bulk-set-active/`). **الإيقاف يمرّ بـ`usePartnerActive`**: يجلب `partners/{id}/deactivation-impact/` ويعرض الرصيد المفتوح والمستندات غير المكتملة (حتى 5 أرقام) في `useConfirm` قبل أي كتابة، والتنشيط مباشر. بطاقة الطرف (`PartnerProfilePage`) تُظهر `InactiveBanner` أعلاها للموقوف، وزر «إيقاف» في شريط أوامرها. **شاشات الدفع** (سند قبض/صرف · شيكات · سندا الإيراد والمصروف · الإشعارات) تجلب `accountingApi.getPartners(type, "all")` وتَسِم الموقوف «(غير نشط)» (`partnerLabelWithStatus`) لأن الدفع له مسموح؛ ومنتقيات المستندات الجديدة تبقى على الافتراضي (نشطون). و`getPartners` يستبدل نسخة Dexie في نطاق كل جلبٍ ناجح (`staleCachedPartnerIds`) فلا يبقى الموقوف أو المحذوف دون اتصال؛ و`subscribeToSuppliers` لم يعد يبني موردين من الصفقات (كان يُعيد الموقوف). **المنتجات (T4)** بالنمط نفسه: `ItemsManagement` يحمل `activeFilter` (`status=` للخادم، ويحترمه التصدير) **منفصلاً** عن مرشّح حالة المخزون `statusFilter`، وصفّ الموقوف `opacity-60` بشارته، وعمود «إيقاف/تنشيط» (صفّ المنتج ببراندات يوقف كل براندَاته معاً عبر `family_member_ids` و`bulk-set-active/`). **الإيقاف يمرّ بـ`useProductActive`** (جلب `deactivation-impact/` ثم `useConfirm` بالرصيد والمسوّدات — `productDeactivationConfirmMessage` في `productActiveStatus.ts` — ثم الكتابة، ويُبطل منتقي المنتجات `invalidatePickerProducts`). كرت المنتج (`ItemForm`) يُظهر `InactiveBanner` وإجراء «إيقاف/تنشيط»، و`ItemQuickEditModal` الشريط بلا زرّ. شاشات التدقيق والتقارير (جرد · حركات · تحويل بين المستودعات · أرصدة المخزون · `ReportRunnerPage` · `checkItemHsCodeUnique`) تجلب `status=all` وتَسِم الموقوف (`productLabelWithStatus`). **المستندات القديمة تعرض الموقوف**: المنتقيات تُخفيه فيُجلب فرداً — `useMissingProducts`/`useMissingPartners` في `hooks/useMissingDocumentRecords.ts` (`missingRecordIds` في `activeStatus.ts`) — ويُعرض بـ`HeldProductOption`/`HeldPartnerOption` (`components/shared/HeldRecordOptions.tsx`) خياراً **للقيمة المحدَّدة وحدها** فلا يُختار لمستندٍ جديد؛ ينطبق على محرّر فاتورة البيع وعروض/طلبيات البيع والتسليم والاستلام ومرتجعي البيع والشراء وفاتورة الشراء وعرض السعر والصفقة (المورّد والبنود)، وشاشات ما بعد البيع: نافذة بطاقة الكفالة (المنتج والزبون والمورد) ونافذة استقبال أمر الصيانة (الزبون والمنتج المعبّآن من بطاقة) وقراءة قطع أمر الصيانة القائم (تتبّع الرقم التسلسلي والتسعير) ونافذة سياسة الكفالة القائمة، وحقل المورد في فاتورة الشراء القديمة. بطاقة الطرف الموقوف تُخفي «فاتورة/عرض سعر جديد» وتُبقي إجراءات الدفع |
| `frontend_v2/constants/publicPages.ts` · `frontend_v2/utils/seoHead.ts` · `frontend_v2/components/PublicPageHead.tsx` | **SEO الصفحات العامة — مصدرٌ واحد** (`PUBLIC_PAGES`: المسار والعنوان والوصف وcanonical مطلق بلا شرطة أخيرة): وسوم الرأس بـReact 19 الأصلي (`PublicPageHead`)، والتصيير المسبق وقت البناء `dist/<route>/index.html` و`dist/sitemap.xml` بـ`lastmod` من آخر commit مسّ مكوّن الصفحة (`seoBuildPlugin` في `vite.config.ts` — استبدالٌ نصّي لا متصفّح)، وحارسُ `public/robots.txt` في `utils/seoHead.test.ts`. وسومُ `index.html` ذات `data-seo` لـHTML الخام فقط ويحذفها `index.tsx` عند الإقلاع. مسارٌ مجهول لزائر بلا جلسة يعرض `components/NotFoundPage.tsx` (`noindex`) بدل الهبوط — وجذورُ التطبيق الداخلية (`ANONYMOUS_KNOWN_ROOTS` في `App.tsx`) تبقى على الهبوط/الدخول. صفحةٌ عامة جديدة تُضاف إلى `PUBLIC_PAGES` وإلى `Allow` في `robots.txt` |

## بنية المكوّنات

39 مجلداً فرعياً تحت `components/`، أهمّها بحسب الدومين: `sales/` · `accounting/` ·
`inventory/` · `logistics/` · `import-flow/` · `partners/` · `procurement/` ·
`finance/` · `hr/` · `reports/` · `settings/` · `superadmin/`.
والمشترك: `kit/` (عُدّة الواجهة) · `common/` · `shared/` · `ui/` · `layout/`.

**ISSUE #87 — شاشتا البداية للقالبين**: `App.tsx` (حالة `dashboard`) تحسم
بـ`utils/homeScreen.ts` (`resolveHomeScreen(template)` — دالّةٌ صرفة، سبق فرع
المدير/الموظف) أيّ شاشةٍ تُرسَم بدل `Dashboard.tsx` العامة، قبل بناء
`core/shell_manifest.py` (ISSUE #83: `start_view: "dashboard"` لكلا القالبين —
مفتاح الشاشة نفسه، والمحتوى وحده يتغيّر): `accounting_firm` ⇒
`components/office/OfficeHomeDashboard.tsx` — ثلاثة عناصر لا رابع (القرار 24
في #46: زبائن المكتب وحالة دفتر كلٍّ منهم · استحقاقات قريبة · أتعاب غير
محصّلة)، يستهلك `practice/dashboard/` (ISSUE #58) كما هي بلا شاشة تنقّلٍ بين
شركات (تلك تبقى في `AccountantOfficeApp`/`OfficeDashboardPage` على `/office`).
`client_book` ⇒ `components/office/ClientBookFinancialPosition.tsx` — إيراد ·
مصروف · ربح · ضريبة صافية للفترة، مع اتجاه ستة أشهر، يستهلك
`ClientSummaryView`/`ClientTrendView` (`accountant_portal`) حرفياً بلا نقطة
جديدة؛ الضريبة الصافية من `client_financial_summary` وحدها (issue #79،
`vat_period_totals`). `general` بلا تغيير. يحرسه `utils/homeScreen.test.ts`.
**مراجعة**: `client_book` صار يُرخَّص لوحدة `accountant_portal` تلقائياً عند
الزرع (`tenants/services.py` — `create_company`، `docs/modules/tenants.md`)،
لكن دفاتر **قائمة** أُنشئت قبل هذا الإصلاح تبقى بلا ترخيص. `ClientBookFinancialPosition.tsx`
يفحص `usePermissions().modules.accountant_portal` استباقياً عبر
`utils/homeScreen.ts` (`resolveModuleGate` — دالّةٌ صرفة) **قبل** أي نداء شبكة:
تحميل الصلاحيات ⇒ هيكل عظمي، `false`/غياب المفتاح ⇒ رسالة عربية صريحة تقول
الناقص وكيف يُفتح (لا 404 خام ولا شاشة بيضاء)، `true` صراحةً ⇒ الشاشة كما هي.

**T-SCAN — التعرّف على رقم**: زرّ البحث في الترويسة (`layout/GlobalSearch.tsx`)
كان روابط سريعة بلا حقل بحثٍ واحد؛ صار يفتح `shared/ScanLookupPanel.tsx` — حقلٌ
واحد يقبل الباركود والسيريال والـIMEI ورمز المنتج وجزءَ الاسم، وزرّ كاميرا
(`shared/BarcodeScannerModal.tsx`) بجانبه. اللوحة **لا تستنتج** نوع الرقم ولا
تفحص صلاحية: `kind` و`scope` وترتيبُ المطابقات تصل محسوبةً من `/api/scan/`.
والروابط السريعة صارت **حالةَ الفراغ** داخلها. والكاميرا تُعطَّل على اتصالٍ غير
آمن ويُكتب السبب **قبل** الضغط (`window.isSecureContext`) — قيدُ متصفحٍ على
`getUserMedia` لا خيارٌ لنا. يحرسها `e2e/scan-lookup.spec.ts` (بما فيه أن
البطاقة كلّها تصل بنداءٍ **واحد**، وأن الزرّ مُعطَّل ومشروحٌ على غير HTTPS).

**العرض الشجري للمنتجات = شجرة + بطاقة**: `items/ItemsManagement.tsx` كان يرسم
شجرة المنتجات (`procurement/invoices/InvoiceCategoryTree.tsx` — شريط 240px
تفرضه `.ktra-tree-panel`) ويترك بقية عرض الشاشة بياضاً، والنقر على منتج أو
تصنيف يفتح كرته في **تبويب جديد**. صارت المساحة بطاقةَ ما هو محدَّد في الشجرة:
منتجٌ ⇒ `ProductTreePane` (فوق `useProductInsights`) · تصنيفٌ ⇒ `GroupTreePane`
(فوق `useGroupInsights`) — والخطّافان في
`frontend_v2/components/items/ProductInsightTabs.tsx` يخدمان البطاقة الجانبية
والصفحتين الكاملتين (`ProductProfilePage` · `GroupProfilePage`) معاً، فلا نسخة
ثانية من تبويبات الكرت. النمط من شجرة الحسابات
(`frontend_v2/components/accounting/AccountingCoaPage.tsx`). الكرت الكامل
والتحرير يبقيان زرّين في رأس البطاقة.

**كبسةُ التصنيف تختار وتكشف**: حيث تُمرَّر `onShowGroup` (شاشة المنتجات وحدها)
تعرض الكبسة الكرتَ المجمّع **وتفتح الفرع** إن كان مطويّاً — ولا تطويه بإعادة
الكبس (الطيّ مهمّة السهم). وطيُّ اللوحة صار `.ktra-tree-rail` (32px بعنوان
عمودي) بدل `.ktra-tree-panel w-10`: الأخيرة تخسر أمام `flex: 0 0 240px` في
`styles/index.css` — القاعدة خارج طبقات Tailwind — فكان «الطيّ» يترك 240px
بيضاء ولا يعيد للشاشة شيئاً. يحرس هذا كلَّه `e2e/items-tree-card-pane.spec.ts`.

**طريقة احتساب تكلفة المبيعات (M2-COGS)**: `frontend_v2/utils/cogsCostMethod.ts` (`COGS_COST_METHOD_OPTIONS` للطرق `fifo` و`avco` و`standard` و`last_purchase`، و`computeCogsExampleRows` لجدول مثال §4 من الطبقات، و`normalizeCogsCostMethod`) يغذّي قسم `cogs-cost-method` وحساب فروقات التكلفة (`cost_variance_account` بلا `allowParents`) وحوار التأكيد قبل تغيير الطريقة وسطر الفروقات في `journal-map` داخل `frontend_v2/components/sales/SalesSettingsPage.tsx` (مع تمرير الحقول عبر `frontend_v2/utils/salesSettingsPayload.ts` و`frontend_v2/services/salesApi.ts`)؛ كما يحمل `frontend_v2/components/items/ItemForm.tsx` حقل «السعر الثابت (التكلفة المعيارية)» (`standard_cost`: فارغ ⇒ `null`، و`0` ⇒ `0`) في تبويب الأسعار، ويقرأ `frontend_v2/components/sales/SalesInvoiceEditor.tsx` الحقل الخادمي `cogs_method_unit_cost` عبر `frontend_v2/utils/salesInvoiceMath.ts` (`expectedUnitCost`، `missingMethodCost`) لحارس البيع بخسارة ولمعاينة سطر الفروقات وتنبيه غياب سعر الطريقة غير الحاجب (`cogs-method-missing-cost`).

**سعر الشراء في جدول المنتجات ورأس الكرت (ITEM-PURCHASE-DISPLAY / M3-COGS)**: عنوان
عمود السعر ورقمه الأساسي في `components/items/ItemsManagement.tsx` — ومعهما عمود
السعر في تقرير الطباعة — يتبعان إعداد `SalesSettings.product_price_column` عبر
`frontend_v2/utils/productPriceColumn.ts` (`productPriceColumnLabel` و
`productPriceColumnHint` و`productPriceValue` و`productPriceDetails`؛ الافتراضي
«آخر سعر شراء»)، وتُعرض الخيارات الأربعة الأخرى داخل `<details>` مغلقةٍ بعنوان
«تفاصيل السعر» **في الخليّة نفسها**: لا عمودٌ ثانٍ، ولا مساس بـ
`kit/KitDenseTable.tsx`/`items/GroupedItemsTable.tsx` (المكوّنان المشتركان
يبقيان بلا ميزةٍ عامّة). ورأس `components/items/ItemForm.tsx` يعرض خارج كل
التبويبات القيمَ الثلاث قبل أي نقرة: «آخر سعر شراء» · «أقلّ شراء (آخر ٥)» ·
«متوسط تكلفة المخزون» (وتسميةُ «سعر التكلفة» في تبويب «أسعار البيع والشراء»
والمجاميع صارت «متوسط تكلفة المخزون» كذلك). و`ProductProfileData` في
`components/items/ProductInsightTabs.tsx` كسب `indicative_purchase_price`/
`_label` بعد أن كان الكرت لا يملك أقلّ الشراء، وصُحّح تلميح المتوسط القديم
(«المتوسط المرجّح لمشتريات المنتج المرحّلة») لأنه وصفٌ لا يطابق `avg_cost`
المشتقَّ من المخزون. **والصفّ المجمّع يبقى على معنى البراند المرجعي** في
`utils/familyGrouping.ts` (لا مجموعَ أسعارٍ ولا متوسطَها ولا نافذةً عالميّة)،
ويسمّي صاحبه صراحةً في التفاصيل فلا يُقرأ سعرُ براندٍ واحدٍ سعراً للمنتج كلّه.
يحرسه `e2e/items-purchase-prices.spec.ts` بأرقامٍ متمايزة (متوسط ٣٠ · أقلّ ٢٠ ·
آخر ٤٠): التفاصيل مغلقةٌ افتراضياً ثم تُفتح، والرأس يعرض الثلاثة قبل تبديل
تبويب، ومنتجٌ بلا شراءٍ مرحَّل يعرض «—» لا متوسط التكلفة، والصفّ المجمّع
يحتفظ بسعر مرجعه، وعند ضبط الإعداد على `inventory_avg` يتغيّر عنوان العمود والرقم الأساسي.

## العقود مع الخادم

| العقد | القاعدة |
|---|---|
| الشركة | كل طلب يحمل `X-Tenant-Id` (و`X-Branch-Id` عند اللزوم) — يضيفها `restApi.ts` |
| الترقيم | نقاط «الفئة أ» **ترقيمها إلزامي** — مرّر `?page=` وإلا قد يُردّ الطلب. الـautocomplete يبقى بلا ترقيم |
| المحدِّدات | منتجات المستندات عبر `listPickerProducts` — `GET /api/lookup/products/` (ISSUE #88؛ خارج `/api/inventory/` كي لا يبتلعه قناع قالب المكتب) لا العقد الكامل |
| الصلاحيات | `/api/permissions/me/` **للعرض فقط** — إخفاء زر ليس حماية |
| الوحدات المرخّصة | غير المفعّلة ترد **404** لا 403 — عالِج الحالتين |
| وضع العرض | `ui_mode` يصل ضمن حمولة `/api/permissions/me/` نفسها (بلا طلب إضافي)، ويُحفَظ بـ`POST /api/tenants/companies/set-ui-mode/` |
| المعجم (ISSUE #82) | `terms` يصل ضمن حمولة `/api/permissions/me/` نفسها — لا تكتب اسم مصطلحٍ حرفياً في شاشة، اقرأه بـ`term(key)` (`usePermissions()`، `utils/terms.ts`) |
| بيان الشريط (ISSUE #83) | `shell` يصل ضمن حمولة `/api/permissions/me/` نفسها — `null` لـ`general`. عرضٌ لا تصريح: أي مستهلكٍ يمرّ شاشاته عبر `filterShellGroups`/`resolveManifestView` (`utils/shellManifest.ts`) قبل الرسم أو التنقّل — لا رسم شاشةٍ يرفضها القناع الحيّ لمجرّد ذكر البيان لها |

## «الوضع السهل» — قناعُ عرضٍ فوق نفس الواجهة

نسخة مبسّطة للتاجر المبتدئ: **قناع لا منتج ثانٍ ولا واجهة ثانية**. لا شاشة جديدة بُنيت،
ولا سطر خادميّ محاسبيّ تغيَّر.

- **عرضٌ لا صلاحية.** يقلّم ما يُعرَض أولاً ولا يحجب مساراً: الرابط المباشر لأي شاشة
  متقدمة يبقى يعمل في الوضع السهل («مخفيّ لا محذوف»)، والحارس الوحيد يبقى الصلاحيات.
  **الصلاحية تحجب والوضع يُرتّب** — والوضع لا يمنح أبداً ما منعته الصلاحية.
- **نقطة التركيب واحدة**: `utils/navAccess.ts` (`linkVisible`) بوسيط `uiMode` اختياري،
  فوق قائمة الشاشات في `utils/uiMode.ts` (`SIMPLE_VIEWS`). حذف الوسيط = السلوك القديم
  حرفياً. **لا تُضِف آلية إخفاء ثانية** فوق القائمة — آليتان متنازعتان هما كيف تموت شاشة
  بصمت. `App.tsx` (التوجيه) لا يُمَسّ.
- **مصدر الحقيقة الخادم**، والـcache المحلي (`ktra_ui_mode::<tenantId>`) لتطبيقٍ فوري بلا
  وميض قبل رد `/permissions/me/`. أي قيمة غير معروفة — خادم أقدم، cache فاسد، حمولة ناقصة
  — تُطبَّع إلى `advanced` (`utils/uiMode.ts` — `normalizeUiMode`). الافتراضي هو التجربة
  الكاملة؛ التبسيط اختيارٌ صريح.
- **الحفظ تفاؤلي ولا يرتدّ تحت يد المستخدم**: الحالة والـcache فوراً ثم POST في الخلفية،
  وفشلُه يُبقي الوضع عاملاً في هذا المتصفح مع toast واحد بنبرة «معلومة» أن الحفظ عبر
  الأجهزة لم يتم — وهو مسار دور `viewer` المعروف (ممنوع من كل كتابة على المنصة).
- **زر التبديل ظاهر في الوضعين** في ذيل الشريط الجانبي (بجوار مبدّل «وضع المحاسب» الذي
  يختفي في السهل): طريق العودة يجب ألا يمرّ بشاشةٍ يخفيها القناع نفسه.
- **قاعدة السقوط للظهور — «يظهر رغم الوضع»**: عنصرٌ يشرح افتراضاً **مطلوباً لم يُحَلّ**
  يبقى ظاهراً في الوضع السهل. في `SalesInvoiceEditor.tsx` (`unresolvedRequiredDefault`):
  محدّد العملة يظهر ما لم تحسمه الإعدادات فعلاً، وتبويب «بيانات أخرى» يبقى ما دام تحذير
  إعدادٍ حيّاً. لا فشل صامت ولا حالة بلا مخرج — وهذه القاعدة فوق أي قائمة إخفاء.
- **العنصر المخفيّ يحتفظ بقيمته وحالته**، فحمولة الوضع السهل مطابقة لحمولة المتقدّم لمن
  ترك الافتراضيات ⇒ **نفس القيد المحاسبي بالضبط**. يسمّره خادمياً
  `sales/tests/test_simple_mode_journal_parity.py`.
- **طبقة «؟»**: `FieldHint` يقرأ الوضع بنفسه ويختفي في المتقدّم (فلا يُنسى الشرط في موضع
  نداءٍ من ثمانية عشر)، ولا يحمل نصاً — كل حرف في `constants/simpleHints.ts`، ومفتاحٌ
  بلا نصّ يعني لا أيقونة لا انكسار.
- **والقناع قناعان** (T-SIMPL2): بعد قائمة الشاشات، قناعٌ ثانٍ للعناصر **داخلها** — سِجلُّه
  `SIMPLE_MASK` في `utils/uiMode.ts` (مفتاحٌ لكل مفهوم ومعه سببُ طيّه مكتوباً)، وأعمدةُ الجداول
  في `SIMPLE_HIDDEN_COLUMNS` بمفتاح الشاشة (اسم `AppView` نفسه). **المفاتيح مفاهيمُ لا مواضع**:
  `doc.tax` واحدةٌ لفاتورة البيع وفاتورة الشراء معاً فلا يفترق الوضعان على شاشتين.
  المطويّ اليوم: تاريخ الاستحقاق · الضريبة (النسبة والعمود وسطور المجاميع وتحذير إعدادها) ·
  خصم السطر · العملة حين تحسمها الإعدادات · رقم المشتغل المرخّص · التبويبات المتقدّمة ·
  شريط أثر التشخيص · فلاتر النوع/الفئة · التعيين الجماعي للنوع · تحليلات المهام في الرئيسية ·
  إدارة التخزين المحلي في الإعدادات · وأعمدةٌ في القوائم الخمس.
- **الغلاف التفاعلي واحد**: `hooks/useSimpleUi.ts` — `show(key, keepIfSet?)` و`columns(cols, screen, keep?)`.
  **لا تكتب `uiMode === 'simple'` في شاشة**، ولا تُضِف مكوّن غلافٍ ثانياً فوقه: آليتان
  متنازعتان فوق عنصرٍ واحد هما كيف يختفي حقلٌ بصمت. الشاشة تبني قائمتها كاملةً (`allColumns`)
  ثم تُمرّرها من القناع — فالوضع المتقدّم يبقى مطابقاً حرفياً لما كان.
- **قاعدة السقوط للظهور على مستوى العنصر** (`keepIfSet` / `keep`): ضريبةٌ محسوبة، استحقاقٌ
  مُدخَل، خصمُ سطرٍ غير صفري، رصيدٌ محجوز، حدُّ ائتمانٍ مضبوط، فلترٌ مفعَّل، رسومٌ بمبلغ —
  كلّها تُعيد عنصرها رغم الوضع السهل. **الإخفاء يقلّم الصفر ولا يُخفي رقماً يغيّر مالاً**،
  ولا يترك قائمةً مُرشَّحة بفلترٍ لا يراه صاحبها. هنا نتجاوز المرجع: في Odoo إطفاءُ مجموعة
  (`group_discount_per_so_line`) يُخفي الحقل ولو كانت قيمته غير صفرية.
- **على القوائم المرقَّمة تُثبَّت حقيقة `keep`** بـ`useKeepOnce`: صفحةٌ واحدة ليست الجدول كلّه،
  وبلا تثبيت يظهر العمود في صفحة ويختفي في التي تليها. العمود **يظهر ولا يعود يختفي**.
- **ولا سطر خادميّ واحد**: العنصر المخفيّ يحتفظ بقيمته، فحمولة الوضعين واحدة ⇒ نفس القيد.
  الدوال الصرفة يحرسها `frontend_v2/utils/uiMode.test.ts`، ومفاتيحُ الأعمدة حارسٌ **نصّي على
  المصدر** `frontend_v2/utils/simpleMaskColumns.test.ts` (مفتاحٌ مطويّ بلا عمودٍ يقابله، أو شاشةٌ
  مسجَّلة لا تستدعي القناع — كلاهما يمرّ صامتاً بلا هذا الحارس)، والرحلة `e2e/simple-ui-mode.spec.ts`.
- **ترتيب المزوّدات مقصود**: `ToastProvider` **فوق** `PermissionsProvider` في
  `frontend_v2/index.tsx` — الأخير يحتاج `useToast` (وهو يرمي بلا مزوّد). لا تُعِد الترتيب.
- الرحلة كاملةً يحرسها `frontend_v2/e2e/simple-ui-mode.spec.ts`.

## اختيار الحساب — الغرض لا شرطٌ لكل شاشة

أي حقل حساب يستعمل `AccountTreeField` (أو `AccountTreePicker` مباشرةً)، ويصرّح
بغرضه بدل أن يكتب شرطه بنفسه: `purpose="cash" | "bank" | "receivable" |
"payable" | "inventory"` تُقرأ من التصنيف المخزَّن `Account.sub_type` الذي
يشتقّه الخادم (`accounting/account_classification.py`)، و`"asset" | "liability"
| "equity" | "revenue" | "expense"` من `account_type`، و`"any"` تقبل الكل.
الحقل المركّب يمرّر مصفوفة (`purpose={['expense','asset']}`).

- **الشجرة تُقصّ لا تُعتّم**: يُعرض القابل للاختيار **وآباؤه** فقط (الآباء
  رماديون للتوجيه)، وما ليس مطابقاً ولا أباً لمطابق لا يُرسم — المخزون لا يظهر
  في حقل الصندوق.
- **الافتراضي مع الغرض**: مطابقٌ **ونشط وورقة**. `allowParents` ترفع شرط الورقة
  وحده (الغرض يبقى) وتأخذها فئتان: فلاتر التقارير ودفتر الأستاذ لأنها تختار
  نطاق عرض لا هدف ترحيل، **وحقول الحسابات الافتراضية في شاشات الإعدادات** لأنها
  حسابات تحكّم يرحّل عليها النظام أصلاً — `sales/services/foundation.py` يبذر
  `1103` في «ذمم العملاء» وهو حساب أب في كل الشركات، فقاعدة «ورقة فقط» كانت
  تعرض المحفوظ ولا تسمح باختياره ثانيةً. التضييق يبقى على منتقيات سطور الحركة.
- **لا طريق مسدود**: صفر حساب مصنَّف لهذا الغرض ⇒ تُعرض الشجرة كاملة **ويسقط
  الغرض عن الانتقاء أيضاً** (`accountTree.ts` (`resolveAccountSelectable`)) —
  إسقاطه عن الرسم وحده كان يترك المستخدم يرى كل حساباته ولا يستطيع اختيار واحد.
  وشرط الشاشة الخادمي لا يسقط أبداً. وزر «عرض الكل» متاح دوماً للخروج من القصّ.
- `isSelectable` تبقى للشرط الخاص بالشاشة (قائمة يحدّدها الخادم) وتُركَّب فوق
  الغرض؛ وحدها كافية لتفعيل القصّ.

**من يصرّح بماذا** (لا شرط حساب محلي باقٍ في أي شاشة):

| الشاشة | الغرض |
|---|---|
| `GroupConstantsPage` · `SalesSettingsPage` | `revenue` · `cash` · `receivable` · `inventory` · `expense` · `liability` حسب الحقل — **كلها `allowParents`** (حسابات تحكّم) |
| `PurchaseSettingsPage` | `cash` + `allowParents` |
| `SalesOrdersPage` · `SalesCustomerPaymentsPage` · `NewSupplierPaymentModal` · `PurchaseInvoiceAccountingPanel` | `cash` (ورقة نشطة) |
| `PurchaseInvoiceAccountingPanel` (حساب البند والرسم) · `InvoiceForm` (حساب الرسم) | `['expense','asset']` |
| `ReportRunnerPage` | `cash` لفلتر `cash_account`، و`any` + `allowParents` لبقية فلاتر الحساب |
| `AccountingGeneralLedgerPage` | `any` + `allowParents` |
| `AccountingJournalEntryPage` (حساب السطر) | `any` — ورقة نشطة، فلا يُرحَّل على حساب عنوان |
| `SettleFromOnAccountModal` | لا غرض: `isSelectable` من قائمة الخادم، ويكسب القصّ بها |
| `SalesInvoiceEditor` (صندوق لوحة التحصيل) | لا غرض: `isSelectable` من صناديق الشاشة نفسها (`accountMatchesPurpose(a, "cash")`) |

`SalesInvoiceEditor` يفحص صناديقه بـ`accountMatchesPurpose(a, "cash")` — لا نسخة
ثانية من الشرط — ويمرّرها إلى المنتقي في لوحة التحصيل، وإلى قائمته المسطّحة في
بقية حقوله.

**تصحيح تصنيف حساب**: بطاقة الحساب في `AccountingCoaPage.tsx` فيها «التصنيف
الوظيفي» — قائمة بالقيم الخمس و«—»، تكتب `sub_type` عبر `PATCH
/api/accounting/accounts/<id>/`. هي مخرج صاحب الشركة حين يصنّف الاشتقاق حساباً
خطأً، فلا يبقى الحقل رهينة تخمينٍ لا يُردّ.

## قيد اليومية — وضعان: بسيط افتراضاً ومتقدّم عند الحاجة

`AccountingJournalEntryPage.tsx` يفتح على **الوضع البسيط**: سطرٌ واحد فيه
البيان والحساب المدين والحساب الدائن والمبلغ. **المبلغ يُكتب مرّة واحدة**
ويملأ الجهتين، فلا فرقَ يُطارَد ولا «تعبئة الباقي». والبيان **ملاحظةٌ واحدة
للقيد كلّه** ترتفع بارزةً فوق السطر (ولا تتكرّر في الترويسة)، ويبقى توليدها
التلقائي «من ح/ … إلى ح/ …» كما كان.

زرّ **«متقدم»** يكشف الشبكة الكاملة كما كانت: سطورٌ بلا حدّ، مدين/دائن لكل
سطر، جهة ومركز تكلفة وبيانٌ لكل سطر. والقيد المركّب (ثلاثة أطراف فأكثر)
**يُفتح متقدّماً حتماً** ولا يقبل الطيّ إلى البسيط — الزرّ يُعطَّل ولا يُخفي
سطراً. الطيّ ممنوع أيضاً على أي سطرٍ محفوظ بلا مبلغ، كي لا يُسقَط بصمت.

الحالة واحدة (`lines`) في الوضعين — الوضع البسيط يكتب على السطرين الأوّلين
لا غير، فالتحقّق والتوازن وحمولة الحفظ مسارٌ واحد لا مساران. حساب الذمم
العامّ (`sub_type` = `receivable`/`payable` وغير مربوط بطرف) يُظهر حقل
«الجهة» في الوضع البسيط أيضاً: رقمٌ على الذمم بلا طرفٍ رصيدٌ لا صاحب له.

## تحصيل فاتورة المبيعات — سطحٌ واحد داخل المحرّر

`SalesInvoiceEditor.tsx` (`collectPanel`) يحمل **لوحة التحصيل** الوحيدة في جانب
المبيعات: «المدفوع نقداً» (بمبلغه وصندوقه) · «المدفوع شيكات» (بمجموعه وصفوفه:
رقم/بنك/استحقاق/مبلغ) · «من رصيد العميل» (تظهر حين يوجد سندٌ مرحّل غير موزَّع) ·
و«المتبقي» **مشتقٌّ للقراءة فقط** يتحرّك مع كل حرف.

- **نداء واحد**: `collectSalesInvoice` (`services/salesApi.ts`) ⇒
  `POST /api/sales/invoices/{id}/collect/`. على المسودة تُحفظ الفاتورة ثم يُمرَّر
  `post_invoice: true` فتُرحَّل وتُحصَّل في معاملة الخادم نفسها — لا ترحيلٌ منفصل
  ولا نافذة وسيطة. وردّ النقطة هو الفاتورة بعد التحصيل، تُطبَّق كما هي بلا جلبٍ ثانٍ.
- **الفائض مسموح ومُعلَن**: تجاوز المدفوعِ المتبقّيَ يُظهر «الفائض N يُسجَّل دفعة
  على الحساب» — والخادم هو من يُرحّله دفعةً مقدَّمة؛ الواجهة لا تقسّم الطلب ولا
  تطرح مسبقاً.
- **الفاتورة النقدية**: تحصيلٌ لا يغطّي إجماليها يرفضه الخادمُ ويرتدّ كلُّ شيء،
  فاللوحة تمنع الإرسال أصلاً وتعرض مخرجَين — «أكمل المبلغ نقداً» أو رفع علامة
  «مدفوعة» لتصير على الذمم. رفضٌ كان بالإمكان منعه شاشةٌ سيّئة لا حارس.
- **اللوحة خارج حاوية الإدخال** في شجرة `KitDocumentShell`: الفاتورة المرحّلة
  تُفتح في وضع العرض حيث تلك الحاوية مخفيّة، والتحصيل عليها من المكان نفسه. وهي
  تظهر في الوضعين السهل والمتقدّم (القناع عرضٌ لا منع).
- **الدفع مسارٌ واحد على الجانبين (T-INTENT)**: `SettleFromOnAccountModal`
  حُذف، ومعه نموذج «وصل دفع للمورد» الذي كان داخل `PurchaseInvoiceAccountingPanel`
  — صار الدفع كلّه من `DocumentPaymentPanel` داخل المحرّر (نقد + شيكات + رصيد
  الطرف في نداء واحد). ثلاثة مداخل لعملٍ واحد كانت تعني ثلاث قواعد تفترق.
- **حفظ الدفعة على المسودة** (`onSaveIntent` ⇒ `payment-voucher/` بيعاً و
  `attach-payment/` شراءً): زرٌّ ثانٍ يظهر على المسودة وحدها بجانب «حفظ وترحيل
  وتسجيل دفعة». يسجّل الدفعة بلا أثرٍ في الدفاتر، فيصير «المتبقي» صفراً موسوماً
  «غير مرحّلة» — ما كان مستحيلاً حين كان تسجيلُ الدفعة يوجب الترحيل.
- **`InvoicePaymentsSection`** (`components/shared/`): جدول دفعات المستند داخله،
  في وضعَي التحرير والعرض على الجانبين — سنداتٌ مرحّلة تُفتح وتُطبع، وصفوفُ
  نيّةٍ تُعدَّل وتُحذف. حلّ محلّ جدولٍ كان يظهر في وضع العرض وحده وزرٍّ مكتوبٍ
  عليه «طباعة السند» يفتح قائمة السندات.
- **«المتبقي» من مشتقّة واحدة**: `deriveInvoiceSettlement`
  (`components/shared/DocumentPaymentPanel.tsx`) تخدم الشريط وعرض المستند
  والطباعة والقائمتين — كانت أربع حسبات في محرّر البيع وحده، إحداها بلا
  `Math.max` فتُظهر متبقّياً سالباً على مسودة.
- **«مدفوعة» — دفعةٌ غير مرحّلة على المسودة، تعبئةٌ على المرحّلة (T-PAYFULL3)**:
  التسديد التام هو الحالة الغالبة، وكتابةُ المبلغ يدوياً كانت ضريبةً عليها.
  الزرّ في شريط المحرّرين (`fillCollectFull` بيعاً · `fillPayFull` شراءً)
  **على المسودة يسجّل دفعةً غير مرحّلة** بكامل المتبقّي — نيّةٌ تُحفظ عبر
  `writeIntent` وتظهر موسومةً في جدول الدفعات، وتتجسّد سنداً واحداً عند
  الترحيل. لا قيدَ يُكتب الآن: مالٌ سجّله المستخدم لا مالٌ تحرّك في الدفاتر.
  **وعلى المرحّلة لا وجود لهذه الحالة أصلاً** (سندٌ أو لا شيء) فيبقى الزرّ
  تعبئةً لخانة النقد والتنفيذ بـ«تسجيل دفعة» — ومعه زرّ «المتبقي كاملاً» في
  اللوحة (`onFillFull`). والأساس على المسودة **`remainingAfterIntent`** لا
  `remaining`: النيّة المحفوظة تتجسّد سنداً عند الترحيل، فالاحتساب بالخام
  يسجّل الدفعة مرّتين — وضغطتان على «مدفوعة» لا تُضاعفانها.
  و**المبلغ يُشتقّ من رقم الخادم بعد الحفظ لا من رقم الشاشة** (T-PAYFULL4):
  نقطتا تعليق النيّة ترفضان ما يتجاوز إجمالي الفاتورة **المخزَّن** — البيع
  يعيد حسابه بـ`recalculate_invoice_amounts` والشراء بـ`payable_total` — فكان
  يكفي فارقُ قرشٍ بين حسبة الشاشة وحسبة الخادم (خصمُ سطر، تقريبُ ضريبة، سطرٌ
  لم يُحفظ) ليردّ الطلب 400 ويبدو الزرّ كأنه لم يعمل. الزرّ الآن يحفظ، ثم يبني
  على ما أعاده الخادم (`handleSaveDraft().detail` · `lastSavedRef`)، ثم يعلّق
  النيّة — والكتابة بدلالة الاستبدال فالضغطة الثانية تُنتج الرقم نفسه.
  وبعد النجاح يُمرَّر إلى **جدول دفعات المستند** حيث يظهر الصفّ فعلاً، وعند
  الرفض يُمرَّر شريطُ الخطأ إلى المرأى: الزرّ في الشريط أعلى الشاشة والسبب
  يسكن رأس المستند، فمن ضغط وهو منزلقٌ إلى أسفل الفاتورة كان يرى «لم يحدث شيء».
- **الكبسة نفسها من القائمتين**: زرّ «مدفوعة» على صفّ الفاتورة غير المسدَّدة
  (`InvoiceList.tsx` · `SalesInvoicesPage.tsx`) يفتحها بـ`?pay=full`، فيقرأه
  المحرّر (`autoFillPayFull` · `autoFillCollectFull`) ويعبّئ اللوحة مرّةً
  واحدة بحارس `ref` **بعد** أن يصل الصندوق الافتراضي — لوحةٌ معبّأة بلا صندوق
  تُغري بضغطةٍ يرفضها الحارس.
- **و«حفظ وترحيل» يسجّل ما في اللوحة لا يبتلعه (T-PAYFULL2)**: الزرّ الأساسي
  كان يحفظ ويرحّل ويمضي، فيضغط المستخدم «مدفوعة» ثمّ إيّاه فتُرحَّل الفاتورة
  **غير مدفوعة** ويبقى الرقم معلّقاً في شاشةٍ تبدو كأنها نفّذته — زرّان
  متجاوران أحدهما يبتلع عمل الآخر. `handleSaveAndPost` على الجانبين يتحوّل
  إلى `submitPayment({ saveFirst: true })` / `submitCollect` متى كانت اللوحة
  قابلةً للإرسال (`payment.canSubmit`): نداءٌ واحد ذرّي (`pay/` · `collect/`
  بـ`post_invoice`) يحفظ ويرحّل ويُخرج السند — أو لا شيء. و«مدفوعة» صارت
  تُعلن ما فعلته وتقول أيُّ زرٍّ ينفّذه؛ وعلى فاتورةٍ بلا بنود تقول «لا مبلغ
  بعد» لا «مسدَّدة بالكامل».
- **سؤال «الاستلام مع الترحيل» يلزم مسار الدفع أيضاً**: `pay/` يرحّل داخله،
  فكان الترحيلُ عبره يترك الإعداد العام يقرّر مصير المخزن وحده — أي أثرٌ
  مخزنيّ يختلف باختلاف الزرّ الذي أطلق الترحيل. `askReceiveChoice`
  (`InvoiceForm.tsx`) مصدرٌ واحد للمسارين، والجواب يسافر في جسم `pay/`
  (`receive_on_post`) إلى `post_to_accounting` نفسها.
- يحرسها `e2e/sales-invoice-collect-panel.spec.ts` و
  `e2e/purchase-invoice-save-and-pay.spec.ts` بـAPI مموَّه — بما فيه أن
  **المستدعي** يعرض اللوحة فعلاً (`tsc` لا يفحص خصائص JSX هنا).

## البحث المدمج — قاعدة واحدة تُختبر وحدها

`utils/autocompleteRank.ts` (`rankOptions`) قاعدةُ ترتيب نتائج `KitAutocomplete`
كلِّها. مقعدها في `utils/` لا في المكوّن لأن ملف JSX لا يمرّ من `node --test`.

- **`keywords`** حقلٌ اختياري على كل خيار: نصٌّ يُبحَث فيه ولا يُعرض — SKU
  والباركود وأرقام كتالوج الموردين والهاتف. قبله كان البحث في الاسم والسطر
  الثانوي وحدهما، فرقمُ المنتج — وهو ما يكتبه البائع فعلاً — لا يجد شيئاً وإن كان
  محمولاً في البيانات.
- **كلّ كلمة تُطابَق وحدها**: «اطار 17» يجد «اطار ميشلان 17». كانت المطابقة على
  النصّ كاملاً فتفشل دائماً مع كلمتين.
- **`onShowMore`**: صفّ «عرض N نتيجة أخرى» حين يُخفي السقفُ مطابقات، ينقل
  الاستعلام إلى الفهرس الكامل (`initialSearch`) بدل أن يصمت عمّا لم يعرضه.
- **فشل الباركود يقول لماذا**: مسحةٌ بلا تطابق تامّ كانت لا تفعل شيئاً في محرّر
  البيع؛ صارت تفتح الفهرس على النصّ نفسه مع رسالة.
- **تخطيط السطرين الاختياري (`twoLineOptions`)**: خاصيةٌ اختيارية على
  `frontend_v2/components/kit/KitAutocomplete.tsx` (`KitAutocomplete`)، مُفعَّلةٌ
  في منتقي المنتج بفاتورتَي البيع والشراء فقط (`SalesInvoiceEditor.tsx`
  و`InvoiceForm.tsx`)؛ تُفرد السطر الأول للاسم (يلتفّ إلى سطرين قبل الاقتطاع)
  والثاني لشارة المخزون والرصيد والأسعار بخط صغير عبر CSS محصور، مع الإبقاء
  على بوابة الخصوصية (`usePriceVisibility`) كما هي.
- يحرسها `utils/autocompleteRank.test.ts` و`utils/productPickerPrices.test.ts`.

## رفع الصور — منطقة واحدة ظاهرة، ولصقةٌ لا يفوز بها إلا واحد

كل إرفاق صورة في التطبيق يمرّ من `frontend_v2/components/ui/FileDropZone.tsx`
(`FileDropZone`): **اختيار بالضغط + سحب وإفلات + لصق من الحافظة (Ctrl+V)** في سطحٍ
واحد يحمل نصّ التلميح ويفحص النوع والحجم ويردّ برسالة `useToast` عربية — لا `alert`
ولا رفضٌ صامت.

- **المنطقة لا ترفع شيئاً.** مخرجها الوحيد `onFiles(files)`، فيبقى قرار الرفع عند
  الشاشة: الفوري ينادي `cloudinaryService.uploadFile` ويرفع `busy`، والمؤجَّل يدفع
  `File[]` في حالته حتى الحفظ. لولا ذلك لارتبط المكوّن بـcloudinary وبنطاق الرفع.
- الحدّ الافتراضي 25 م.ب = **سقف الخادم الحقيقي** (`core/media_views.py` —
  `MAX_UPLOAD_BYTES`)، فالفحص هنا تجربةُ استخدام لا حماية؛ الحماية خادمية كما هي.
- `variant='compact'` للخانات والصفوف الضيّقة، و`capture` يمرّ كما هو لكاميرا الهاتف،
  و`previewUrls` + `onRemove` تعرضان شبكة المعاينة مع الحذف لمن لا معاينة خاصة له.
- **`ariaLabel` حين يُقصّ النصّ المرئي**: الاسمُ المتاح للحقل كان يتبع `hint`، فمربّعٌ
  ضيّق يختصر عبارته (`hint="إدراج صورة"`) يفقد وصفَه لقارئ الشاشة معه. الوصف الآن
  لا يتبع الحيّز — `ariaLabel` يُكتب على `<input>` مستقلاً عن التلميح.

**توجيه اللصق** يسكن `frontend_v2/utils/clipboardImage.ts`: سجلٌّ لمناطق اللصق
بمستمع `paste` **واحد** على المستند مهما بلغ عددها، وكل لصقة تذهب إلى **منطقة واحدة
على الأكثر** يحسمها `resolvePasteZone` — دالة صرفة مُختبَرة في
`frontend_v2/utils/clipboardImage.test.ts`. الترتيب:

1. هدف اللصق داخل عنصر منطقة مفعّلة ← تلك المنطقة (الأعمق أولاً).
2. الهدف حقل نصّي (`input`/`textarea`/`contenteditable`) ← **لا منطقة**؛ لصق النصّ
   لا يُخطَف أبداً.
3. وإلا ← صاحبة آخر نشاط (نقر/تركيز/سحب داخلها، أو التركيب لمن لا تشترط تفاعلاً) —
   فالنافذة المفتوحة فوق الصفحة تكسب لصقتها، والشاشة ذات المنطقة الواحدة تبقى
   «Ctrl+V في أي مكان» كما تعوّد المستخدم.
4. لا منطقة مؤهّلة ← لا شيء.

- `interactionRequired` (صفوف متكرّرة كأقساط الفاتورة): لا تفوز أبداً بترتيب التركيب،
  بل بالاحتواء أو بعد نقر/سحب صريح داخلها — فلا يخطف صفٌّ لصقة جاره.
- `usePasteImageUpload(onFiles, enabled)` بقيت **غلافاً رفيعاً** فوق `usePasteZone`
  بمنطقة تغطّي الشاشة كلها: الشاشات التي كانت تستعملها لم تتغيّر ودخلت قاعدة الفائز
  الواحد مجاناً — ولم يوجد نمطان في المستودع في أي لحظة.
- **العطل الذي أزاله السجلّ**: قبله كان كل مستهلك يركّب مستمعاً خاصاً به على المستند،
  فمستهلكان مركَّبان معاً يرفعان الصورة الملصوقة **مرتين**.
- توزيع الصور الملصوقة على خانات ثابتة العدد (شاشة المنتج: ثلاث خانات) قاعدةٌ واحدة
  صرفة: `frontend_v2/utils/imageSlots.ts` (`fillFirstEmptySlots`) — أول خانة فارغة،
  ثم التالية بالترتيب، وما زاد يُعاد عدده لتخبر الشاشة المستخدم به.

## المستند مركز سياق — تبويبات فاتورة المبيعات

`SalesInvoiceEditor.tsx` يمرّر إلى شريط تبويبات `KitDocumentShell` سبعةَ
تبويبات، ثلاثةٌ منها سياقية في `components/sales/InvoiceContextTabs.tsx`:
**حركة المخزون** · **حساب العميل** · **المرفقات**. ومعها القائمُ سلفاً: سجل
النشاط (`EntityActivityLog`) والحركات المالية المرتبطة (`DocumentPaymentsTab`).

- **الكسل بالبناء لا بالحيلة**: الغلاف يرسم `tab?.content` للتبويب النشط وحده،
  فعنصر React المُنشأ في المصفوفة لا يُركَّب ولا يجلب حتى يُفتح تبويبه. فتحُ
  الفاتورة لا يُصدر أياً من نداءات التبويبات — يقيسه
  `e2e/sales-invoice-context-tabs.spec.ts` بعدّ النداءات.
- **موضع التبويب في المصفوفة لم يعد يهمّ**: الغلاف صار يتتبّع التبويب النشط
  بمعرّفه (`utils/tabSelection.ts`)، فإدراج تبويب في الوسط وقت التشغيل لا يزيح
  المستخدم. كانت القاعدة سابقاً «ألحِقه آخر القائمة» — وقد سقطت.
- **المرفقات وحدها خارج `showAdvancedTabs`**: إرفاق صورة إيصال فعلٌ أساسي لا
  متقدّم. وهي تُحفظ **فوراً** عبر نقطتها الخاصة لا مع حفظ الفاتورة، فتبقى
  ممكنةً على فاتورة مرحّلة (لا تُعدَّل بـPATCH أصلاً)، وترث اللصق والسحب من
  `FileDropZone` بلا مستمعٍ ثانٍ.
- **«قبل/بعد» يأتي من الخادم**: `anchor` في ردّ `customer-ledger/` — مرساةُ
  `partner_account_statement` نفسها. **لا تحسب الأثر في الواجهة**، وحقلا
  `customer_balance_*_invoice` في حمولة الفاتورة تقريبٌ لا يطابق كشف الحساب
  (أُزيلا من عرض المستند لهذا السبب — التفصيل في `docs/modules/sales.md`).
- **شريط الحالة يحمل «رقم الحركة»** بجانب رقم القيد — سلوكٌ موروث من الشاشة
  الكلاسيكية (سببه مؤرشَف في `docs/aseel_reference/invoices.txt`: «رقم الحركة
  المخزنية المسلسل… يمكن استخدام هذا الحقل للاستعلام عن الحركات»؛ أرشيفٌ لا
  مرجع تصميم). يصل ضمن حمولة الفاتورة
  (`stock_movement_no`) فلا يكلّف نداءً.

## «هل تعلم» — تلميحات سياقية

بطاقةٌ واحدة تشرح ميزةً قائمة قليلة الاستعمال، تسكن الفراغ أسفل الشاشة الحالية.
ثلاثة ملفات لا رابع لها:

- `frontend_v2/constants/tips.ts` — **كل النصوص العربية هنا وحدها**، عشرة تلميحات،
  لكلٍّ `key` و`view` (شاشة الظهور) وعنوان وسطران و`targetView` اختيارية. نوعا
  `view`/`targetView` هما `AppView`، فمفتاح شاشةٍ مخترَع يكسر البناء بدل أن يمرّ
  تلميحاً يتيماً لا يظهر أبداً.
- `frontend_v2/utils/didYouKnowPref.ts` — كل القواعد، دوالّ صرفة تُختبر بلا متصفح:
  الاختيار (`pickTip`)، والتفضيل لكل مستخدم في `localStorage` بمفتاح
  `ktra.didYouKnow:<userId>`، وقاعدة المساحة (`hasRoomForTip`).
- `frontend_v2/components/ui/DidYouKnow.tsx` — العرض وحده، مركَّبٌ **مرّة واحدة**
  في `App.tsx` داخل `<main>`، بلا حرفٍ عربيّ من نصوص التلميحات.

القواعد:

- التلميح يظهر في **شاشته وحدها** — تلميح الشيكات في شاشة الشيكات لا في الرئيسية.
- **يُعرض مرّتين ثم يُطوى وحده**، وزرّ «لا تُظهر هذا مجدداً» يُنهيه فوراً — لكل
  تلميح على حدة ولكل مستخدم على حدة. وعند التساوي يفوز الأقلّ ظهوراً فتتناوب
  التلميحات بدل أن يستهلك واحدٌ رصيده ثم يبدأ الذي يليه.
- **المساحة تُقاس فعلياً** من حارسٍ صفريّ الارتفاع في نهاية التدفّق، وبعد أن يهدأ
  ارتفاع المحتوى (قياسٌ فوريّ كان يُظهر البطاقة لحظةً ثم يبتلعها حين يصل الجدول).
  بلا متّسع لا تُعرض أصلاً: لا تزيح عنصراً ولا تطفو فوقه.
- **الأهلية مشتقّة** من `utils/viewPermissions.ts` و`utils/uiMode.ts` لا من حقل
  صلاحية يُكتب في التلميح — نسخةٌ ثانية من خريطة الصلاحيات كانت ستنحرف بصمت. وهي
  تشمل شاشة التلميح **نفسها** لا وجهته وحدها: `App.tsx` يعرض صفحة «لا تملك صلاحية»
  (أو لوحة التحكم لقناع القالب) حين تُحجب الشاشة بينما تبقى `appView` على الشاشة
  المحجوبة.

التفضيل محليّ لا خادميّ عن قصد: عدّاد الظهور محلّيٌ بطبعه (كتابة كل ظهورٍ للخادم
ثرثرةٌ بلا مقابل)، وثمنُه المدفوع صراحةً أن «لا تُظهر مجدداً» لا يتبع الحساب عبر
الأجهزة — و`didYouKnowPref.ts` هو المقعد الوحيد للتبديل لاحقاً إلى حقلٍ على
العضوية (على غرار `ui_mode`) بلا مسّ المكوّن. برهانها
`frontend_v2/utils/didYouKnowPref.test.ts` و`frontend_v2/e2e/did-you-know.spec.ts`.

## التبويبات المتصفّحية — «من أين جئتُ» و«إلى أين أرجع»

الأصيل تطبيق MDI يعرف نوافذه؛ المتصفّح لا يعطي التطبيق هذه القائمة. النظام يفتح
مستنداته في تبويبات جديدة عبر **مصدر واحد** — `frontend_v2/utils/openInNewTab.ts`
(`openInNewTab`) — فبُنيت فوقه ثلاث قطع:

- **`utils/tabLink.ts`** — مناولةٌ وحضور. عند الفتح يُكتب سجلّ محلي بمُعرّف
  التبويب الفاتح واسم شاشته، ويُلحق رمزٌ عابر (`_ktab`) **بالمسار الداخلي وحده**،
  **في المرساة (`#`) لا في الاستعلام (`?`)**. التبويب الجديد يلتقطه في
  `captureTabHandoffOnBoot()` **قبل إقلاع React** (`index.tsx`، بجانب
  `applySkinOnBoot`)، يستهلك السجلّ مرّةً واحدة، وينظّف الرابط بـ`replaceState` —
  فلا يرى الموجّه الرمزَ العابر ولا يتسرّب إلى رابطٍ يُنسخ. `sessionStorage`
  و`window.name` كلاهما مرفوض هنا: يسقط مع `rel="noopener"` الذي نفتح به.

  **ولماذا المرساة؟** مفتاح `Cache API` يشمل الاستعلام ويتجاهل المرساة، و`sw.ts`
  يخزّن كل تنقّل ناجح (`networkFirst`). فرمزٌ استعلاميّ — وهو UUID جديد لكل فتحة —
  كان يترك نسخةً دائمة من `index.html` في كاش المتصفّح **لكل تبويب يُفتح**، بلا
  سقف حتى النشرة التالية (`purgeCachedApiResponses` لا يمسّ إلا `/api/`). مقيسٌ في
  المتصفّح: ثلاث فتحات ⇒ 3 مدخلات بالاستعلام مقابل مدخل واحد بالمرساة. والمرساة
  لا تُرسَل للخادم أصلاً فلا تلوّث سجلّات الوصول ولا كاش أي وسيط. **لا يظهر هذا في
  التطوير إطلاقاً**: الـservice worker مُطفأ هناك (`devOptions: { enabled: false }`)
  — فأي معامل عابر جديد على مسارٍ يُتنقَّل إليه يجب أن يُقاس على بناء الإنتاج. والحضور عبر `BroadcastChannel` باسم `ktra-tabs`،
  **بلا نبضٍ دوري** (مؤقّتٌ يعيد الرسم كل بضع ثوانٍ عطلٌ معروف في هذا المستودع):
  إعلانٌ عند الإقلاع وعند تغيّر الشاشة، ووداعٌ عند `pagehide`.
- **`components/layout/TabAwareness.tsx`** — `TabOriginChip` يومض وميضةً واحدة
  (نصف ثانية، `.ktra-flash-once`) ثم يهدأ إلى شارةٍ تقول «تبويب جديد · من
  «كذا»»؛ و`LinkedTabHint` لمحةٌ **واحدة لكل تبويب** عند ضغط «رجوع» تذكّر بالتبويب
  الآخر. لا زرّ «انتقل إلى ذلك التبويب» عمداً: المتصفّحات تمنع `window.focus()`
  من تبويبٍ غير مُفعَّل و`noopener` يقطع المقبض، وزرٌّ لا يعمل أسوأ من غيابه.
- **`utils/backTarget.ts` + `hooks/useAppBack.ts`** — زرّ «رجوع». كان
  `navigate(-1)` عمياء، وفي تبويبٍ فُتح على مستند مباشرةً لا سابقة فيه: الضغطة
  بلا أثر أو تقذف المستخدم خارج التطبيق. الآن `history.state.idx` (يكتبه
  `react-router`) يحسم: `> 0` رجوعٌ حقيقي، وإلاّ انتقالٌ إلى **قائمة الشاشة
  نفسها** (`VIEW_PATHS[activeView]` يمرّره `App.tsx` إلى `AppLayout` ثم
  `Breadcrumb`) أو الرئيسية — واسم الوجهة يُكتب على الزرّ. الاسم المتاح يبدأ
  دائماً بـ«رجوع» ليبقى للزرّ هوية ثابتة (وشرط WCAG 2.5.3).
  وتبويبٌ فتحته شاشةٌ في التطبيق يعرف **مكانَ فاتحه بالضبط**: المناولة تحمل
  `openerPath` (المسار باستعلامه وقت الفتح) فيرجع الزرّ إلى القائمة بفلترها وصفحتها
  وصفّها المختار لا إلى رأسها (#73/#69) — ويُقدَّم على قائمة الشاشة، ويُرفض إن كان
  خارجياً أو هو الصفحةَ نفسها. شرطُه أن تحفظ القائمةُ حالتَها في الرابط كما تفعل
  `components/sales/SalesCustomersPage.tsx` (`q`/`tier`/`status`/`page`/`sel`).

قواعد هذه المنطقة:

- **`prefers-reduced-motion` يُسقط الحركة ويُبقي الشارة** — المعلومة ليست حركة،
  وإخفاؤها مع الحركة يحرم مَن يحتاجها أكثر.
- **المؤشّر مرّةً لا متكرّراً**: المناولة تُستهلَك عند أول قراءة، فتحديث الصفحة لا
  يعيد المؤشّر؛ ولمحة «لديك أيضاً» علَمٌ على مستوى الوحدة لا حالة مكوّن.
- **إعلانان لا واحد**: التبويب الجديد يعلن عن نفسه، **والفاتح يعلن أيضاً**
  (`toast`) — المتصفّح قد يفتح التبويب في الخلفية فلا يرى المستخدم شيئاً ويظنّ
  الضغطة لم تعمل.
- **كل فتحٍ لمسار داخلي يمرّ بـ`openInNewTab`** لا بـ`window.open` مباشرةً، وإلاّ
  وصل التبويب بلا هويّة. (نوافذ الطباعة والصور `window.open("")` تبقى كما هي —
  ليست شاشات تطبيق.)
- سجلّات المناولة التي لم تُلتقط (تبويبٌ حجبه مانع النوافذ) تُكنَس عند كل إقلاع
  (`sweepStaleHandoffs`) فلا تتراكم في `localStorage`.

البراهين: `utils/tabSelection.test.ts` · `utils/tabLink.test.ts` ·
`utils/backTarget.test.ts` · `e2e/new-tab-indicator.spec.ts` (تبويبان حقيقيان) ·
`e2e/sales-customers-back-keeps-place.spec.ts` ·
`e2e/back-button.spec.ts`.

## T-WIN — النوافذ العائمة وشريط الإجراءات

**النافذة العائمة للمحتوى الثانوي وحده.** المستند الرئيسي يبقى ملء الشاشة كما في
Odoo/Zoho — لا MDI حرّ: هو يخالف نمط الويب ويهدم قرار «المُمرِّر الواحد»
(`main.app-content`). العائم هو ما يُقارَن بالمستند أو يُستدعى أثناءه: بطاقة
المنتج، معاينة الملف، الحاسبة.

`components/kit/KitFloatWindow.tsx` — نافذةٌ واحدة تُسحب من شريط عنوانها
وتُحجَّم من حوافها الأربع وزواياها الأربع. `portal` إلى `body`، و`role="dialog"`،
وESC، وحبس Tab وإعادة التركيز لمن فتحها، وشريط سفلي مثبَّت (`footer`) لأزرار
القرار فلا تنزلق مع المحتوى. تحت 768px تصير لوحاً ملء الشاشة بلا سحب ولا تحجيم
والهندسة المحفوظة تُتجاهل.

الحساب كلّه في `utils/windowGeometry.ts` نقيّاً بلا DOM (مُختبَر في
`windowGeometry.test.ts`) والحلقة المؤشِّرة وحدها في `hooks/useDragResize.ts`:
Pointer Events + `setPointerCapture` — حدثٌ واحد للفأرة واللمس والقلم، ولا يسقط
السحب السريع كما يسقط في نمط `mousemove` على المستند.

**الموضع بـ`left/top` بكسلاً خاماً فلا قلب إشارة في RTL** — بخلاف عرض الأعمدة في
`columnWidths.ts` حيث الحافة نفسها تنعكس.

**الهندسة تُحفظ في `ktra:win:<الاسم>`، وتُقصّ عند الاسترجاع** — شاشةٌ تغيّر
مقاسها بين جلستين تُعيد نافذةً محفوظةً خارج المرأى بلا هذا القصّ.

**شريط الإجراءات**: `layout/ActionBarRail.tsx` يلفّ `GlobalActionBar` بجهةِ
إرساءٍ محفوظة في `ktra:actionBarDock` (`right` افتراضاً · `left` · `top`).
`top` يعرض حرفياً الترميز الأفقي التاريخي في شريط العنوان — فهو مفتاح التراجع
وهو المفروض على الجوال (بلا كتابة تخزين، فتفضيل الحاسوب يبقى). الرفّ يُحقن
بـ`createPortal` لأن شريط العنوان سياق تراص (قاعدة 4.1).

**سلّم z الجديد مضاف لا مُعاد ترقيمه**: `--z-float-rail: 60` · `--z-window-mask: 80`
· `--z-window: 81` — فوق لوح المنتقي (70) وتحت طبقة المنبثقات (10000+) عمداً:
قائمة إكمالٍ تُفتح داخل نافذة يجب أن تعلوها.

البراهين: `utils/windowGeometry.test.ts` · `e2e/kit-float-window.spec.ts` ·
`e2e/action-bar-dock.spec.ts`.

**شريط الوصول السريع يُطوى — وشريطُ الإجراءات لا يُخلط به**: `layout/QuickAccessBar.tsx`
هو الشريط الأفقي أعلى المحتوى (رجوع + مسار الشاشة + بطاقات الاختصارات + مرسى
«مرشد الرحلة»)، وهو شريط **وصول** لا **إجراء** — `ActionBarRail` أعلاه شيء آخر.
يُطوى بزرّه أو بـ`Ctrl+F1` (وتر طيّ شريط أوامر Office)، والتفضيل يُحفظ **لكل
مستخدم** في `ktra.quickBar.open:<id>` (`utils/quickBarPref.ts`) — جهاز المحلّ
مشترك، وطيّ صاحبه لا يسلب موظّفه زرّ «رجوع». ثلاث قواعد لا تُكسر:

1. **الطيّ ارتفاعٌ صفر لا حذفٌ من الشجرة** (`grid-template-rows: 0fr`):
   `ImportJourneyGuide` يمسك عقدة `#import-guide-slot` مرّةً بـ`getElementById`
   ويصبّ فيها `createPortal` — حذفُ العقدة يترك البوابة تصبّ في عقدةٍ منفصلة
   عن الصفحة، فيختفي زرّ «مرشد الرحلة» ولا يعود بالبسط.
2. **`inert` مع `aria-hidden` عند الطيّ** — بلاه يبقى المخفيّ في مسار `Tab`.
3. **اللسان يبقى مرئياً دائماً مطويّاً** — لا إخفاء تلقائي ولا حالة بلا مخرج.

ومعها حارسٌ في `components/kit/useKitKeymap.ts`: المفاتيح الوظيفية هناك
**مجرّدة**، فأيّ وترٍ مع `Ctrl`/`Meta` لا يُفهم مفتاحاً مفرداً (كان `Ctrl+F1`
يفتح بحث المستند معه، و`Ctrl+F5` يُطلق إجراء `F5` مع إعادة تحميل المتصفّح).

البراهين: `utils/quickBarPref.test.ts` · `e2e/quick-bar-collapse.spec.ts`.

**الشاشات الشاذة عادت إلى الغلاف**: `frontend_v2/components/inventory/StockLevelsPage.tsx` و
`frontend_v2/components/inventory/StockMovementsPage.tsx` كانتا `div` بأنماط inline (35 موضعاً) خارج
`KitDocumentShell`، وشاشات البيانات الخام الأربع كانت بطاقةً مرتجلة في
`frontend_v2/components/sql/SqlDataPageShell.tsx`. الثلاثة صارت على الغلاف الموحّد بنصوصٍ لم تتغيّر
حرفاً — والأربع ورثت ذلك بتعديل ملفِ إطارهنّ وحده.

**دَينٌ معلوم**: 141 نمطاً مضمّناً باقياً في `frontend_v2/components/sql/` (‏`SqlDealsPage.tsx` وحدها 86) — مخالفةٌ لقاعدة «Tailwind فقط» سابقة لهذا العمل،
تُنظَّف في مهمة مستقلّة لأن تحويلها الآلي بلا تحقّقٍ بصري يخاطر بكسرٍ صامت.

## «العروض والطلبيات» — عرضٌ وطلبيةٌ مستندان لا لافتة واحدة

*(ISSUE #113، مواصفة #108 §٤/§١٢)*

كانت شاشة `price-offers` («عروض الأسعار») تخلط مستندين بلافتة UI محضة
(`offerType` على `PriceOfferForm.tsx`) لا تُحفظ في الخادم إطلاقاً — من اختار
«طلبية إلى مورد» كان يُنشئ فعلياً `PurchaseOrder`/`LogisticsDeal` مباشرةً
بأسعارٍ وهمية (لا مكان كان لكميات بلا أسعار). بعد ISSUE #112 (`PurchaseRFQ`
حقيقي بلا سعر إلزامي) صار الفصل حقيقياً: `PriceOfferManagement.tsx` تبويبان —
«العروض والأوامر» (كما كان، `SupplierQuotation`/`PurchaseOrder`) و«الطلبيات»
الجديد (`PurchaseRFQForm.tsx` فوق `services/procurementDocumentsApi.ts`
نقاط `purchase-rfqs/`). `offerType` **حُذف بلا بديل** من `types/offer.ts`،
`PriceOfferForm.tsx` (صار محرِّر «عرض» وحده)، و`firestoreService.ts`.

**مصفوفة الأعمدة — الوصلة الجديدة الوحيدة في المواصفة**:
`frontend_v2/utils/procurementColumns.ts` — دالّة نقية `(نوع المستند، نطاق)`
← أعمدته، تقرأ منها الشاشة وتُبنى عليها مستقبلاً الطباعة وExcel (خارج نطاق
هذه التذكرة). **ثلاث مجموعات**: `getScreenColumns` (كل الأعمدة) ·
`getPrintColumns`/`getSupplierColumns` (**قائمة سماح لا قائمة منع** —
`PRINT_ALLOWED_KEYS`/`SUPPLIER_ALLOWED_KEYS`، فعمودٌ يُضاف غداً إلى الشاشة لا
يخرج تلقائياً). `estimatedPrice` (السعر التقديري، طلبية فقط) و`lowestPrice`
(أقل سعر) لا يدخلان قائمتي السماح أبداً. `scope` بقي في التوقيع (توافق
مواصفة #108) **بلا أن يغيّر شيئاً** — كود HS خرج من المصفوفة كلّها فسقط بُعد
النطاق معه؛ اختبار `procurementColumns.test.ts` يُثبت التطابق الحرفي بين
`scope='local'`/`'import'`.

**«أقل سعر» — حكمُ وضوح العملة**: `frontend_v2/utils/purchasePriceHint.ts`
يبني رقاقات العرض من ردّ `purchase_price_list` (`core/pricing.py`). «أقل
شراء» بالعملة **الأساسية** بينما «آخر شراء» بعملة الفاتورة المصدر (ISSUE
#111) — عرضهما بلا تمييز يجعل مستخدماً يشتري بالدولار يرى «آخر شراء ١٢»
بجانب «أقل شراء ٤٣٫٢٠» ويحكم أن الأقلّ معطوب. `buildPurchasePriceHintChip`
يُلحق «(بالعملة الأساسية)» بتسمية «أقل شراء» صراحةً — ومُستعمل في منتقي
بند الطلبية (`PurchaseRFQForm.tsx`)؛ أمّا قائمة بحث المنتج في فاتورة الشراء
(`InvoiceForm.tsx`) فتمرّ عبر `utils/productPickerPrices.ts`
(`pickPurchasePickerPrices`) لإبقاء «آخر شراء» من مورد الفاتورة وحده
(بفلترة `kind === 'last'`، أو «آخر —») في السطر الثاني تحت الاسم الكامل
دون «أقل شراء». `computeDeltaPercent` يبني الفارق
المئوي الملوّن في عمود «أقل سعر» **الكامل** داخل «عرض» (`PriceOfferForm.tsx`)
— `null` بلا أساس مقارنة (لا مقارنة مُختلَقة، على غرار مواصفة #108 §٨).

`utils/documentBadges.ts` اكتسب نوعاً رابعاً `"rfq"` (معرّف `rfq-<id>`، أربع
حالات لا أكثر).

**أُنجِز لاحقاً (ISSUE #113 / مواصفة #108 §٤)**: `SupplierQuotationLine` صارت
تحمل `unit_of_measure` كتوأمها `PurchaseRFQLine` اسماً وطولاً، فعمود «وحدة
القياس» مفعَّلٌ على شاشة «عرض» أيضاً.

**ISSUE #133 §٤ — ملاحظتان على سطر العرض، في المحرِّر لا في المصفوفة وحدها**:
`PriceOfferForm.tsx` كسب عمود «ملاحظات» يجمع الاثنين في خليّةٍ واحدة مفصولَين
بصرياً — نصُّ المورّد (`supplierNote`) **للقراءة فقط** منسوباً إليه صراحةً
(«المورّد: «…»»)؛ الخادم يقفله (`read_only_fields`) والواجهة لا ترسله أصلاً.
وتعليقنا (`internalNote`) يُفتَح للكتابة بنقرة ويُحفَظ مع العرض ضمن حمولة
البنود (`quotationLinesToApi` في `components/legacy/firestoreService.ts` —
الحقلُ الوحيد الذي يفرّق حمولة العرض عن حمولة الطلبية والفاتورة، فتلك لا حقلَ
لها به). وختمُ التعليق (من ومتى) خادميٌّ لا يُرسَل من هنا: كلُّ تعديلٍ محليّ
يمحوه من العرض ويضع «لم يُحفظ بعد» مكانه، فلا يُنسَب نصٌّ جديدٌ إلى كاتب النصّ
القديم حتى يعود الختم بحفظٍ ناجح.

## مصفوفة الموردين — شاشةٌ مستقلّة عند الطلب (ISSUE #116، مواصفة #108 §٨)

`components/procurement/price-offers/RfqComparisonMatrix.tsx` — تُفتح من
زرّ «مقارنة الموردين وترسية» في `PurchaseRFQForm.tsx` (طلبيةٌ `sent`)، **لا
تُركَّب على المحرِّر اليومي أصلاً** — الفتح تفاؤليّ عبر حالة مكوّن
(`showComparison`)، فلا نداء شبكة قبل الطلب الصريح.

- **ثلاثة أعمدة مثبَّتة أفقياً** (الصنف · الكمية · السعر التقديري) بـ`sticky`
  و`insetInlineStart` — **المنطقيّ لا `left` الخام** (على نمط `AttendancePage.tsx`
  `sticky start-0`) — فلا ينقلب الاتجاه في RTL. قاعدة `T-WIN`
  (`left/top` يحتاج قلب إشارة يدوياً) تنطبق هنا حرفياً على أعمدة الجدول لا نافذة عائمة.
- **خطُّ الأساس هنا `estimated_price` لا «أقل سعر»** (ذاك عمود العرض الواحد،
  #113 أعلاه) — العمودان لا يجتمعان في شاشةٍ واحدة، والفرق مقصود: هناك تُحاكَم
  المورّد إلى تاريخك، وهنا تُحاكَم الموردين إلى هدفك.
- **لا نسخة ثانية من حساب النسبة**: `computeDeltaPercent`
  (`utils/purchasePriceHint.ts`، #113) يُستدعى هنا أيضاً — فقط بخطّ أساسٍ
  مختلف (`estimated_price` بدل «أقل سعر»). الخادم لا يحسب نسبةً مئوية أبداً؛
  يعيد الأرقام الخام (تقديريّ وسعر كلّ موردٍ، كلاهما بالعملة الأساسية) فقط.
- **بندٌ بلا سعر، أو لم يُسعّره موردٌ بعينه، يُعرَض «—» — لا صفراً**: كلا
  الحالتين `null` من الخادم (`estimated_price` على البند، أو `prices[lineId]`
  عند المورد)، والمكوّن يفرّق بينهما عرضاً لا منطقاً.
- **الترسية من داخل المصفوفة وحدها الآن**: `awardPurchaseRfq(id, supplierId)`
  (`procurementDocumentsApi.ts`) صار يشترط مورداً — الزرّ في تذييل عمود
  المورد (`goods_total_base` + زرّ «ترسية») خلف `useConfirm` (لا تراجع بعد
  الترسية). `PurchaseRFQForm.tsx` لم يعد يرسي مباشرةً من شريط أدواته.

## مسودّات المستندات المحلية — «ما كُتب لا يضيع» (ISSUE #118، مواصفة #109)

بلاغ المالك: من يعمل بمستندٍ ويغادر بلا حفظ يخسر كل شيء. الجرد (#102) وجد
**٤٩ محرِّر مستندٍ في الواجهة، واحدٌ منها يحفظ تلقائياً** (`SalesInvoiceEditor`،
وفيه ثلاثة عيوب — أدناه)، وفاتورة الشراء **لا تحفظ اليوم شيئاً إطلاقاً** فكانت
أول مطبَّق عليه. التدرّج محسوم في المواصفة: فاتورة الشراء ← عرض السعر والطلبية
← فاتورة البيع (إصلاح عيوبها) ← البقية بحسب الاستعمال — هذا القسم يوثّق
الوصلة المشتركة وتطبيقها الأول (فاتورة الشراء) لا الأربعة معاً.

**IndexedDB محلياً فقط — لا جدول خادمي ولا رفع.** الباب الخادمي مقفل من جهته:
`next_invoice_number` يُستدعى داخل `create` فيحرق رقماً لكل مسودة مهجورة
(١٤ شاشة تفعل ذلك)، و`create` يرفض نصف المستند — وهو بالضبط ما نريد إنقاذه.

**وحدة القرار — الوصلة الجديدة الوحيدة**: `frontend_v2/utils/documentDraft.ts`
دوالٌّ نقيّة بلا React (`buildDocumentDraftKey`، `shouldPersistDraft`،
`evaluateDraftRestore`، `isDraftExpired`/`selectExpiredDraftKeys`) —
`node --test` يشغَّل عليها وحدها (سابقة: `offlineTenantScope.ts`،
`idleSession.ts`). الخطّاف `frontend_v2/hooks/useDocumentDraft.ts` غلافٌ رقيقٌ
فوقها بلا قرار خاص به:

```
useDocumentDraft({ docType, docId, payload, isTouched, onRestore, isPosted?, docUpdatedAt? })
```

- **هويّة المسودة**: مستندٌ قائم ⇒ `(شركة، نوع، معرّف المستند)`؛ مستندٌ جديد
  ⇒ `(شركة، نوع، معرّف التبويب)` — يعيد استعمال `utils/tabLink.ts` (`tabId()`)
  لا يخترع معرّفاً ثانياً، فالعطب القائم في `SalesInvoiceEditor` (مفتاح واحد
  `"new"` لكل الفواتير الجديدة) لا يتكرر هنا. العزل بالشركة يعيد استعمال
  `tenantScopedOfflineKey`/`isOfflineRecordForTenant` (`utils/offlineTenantScope.ts`)
  حرفياً — لا نسخة ثانية من قاعدة العزل.
- **متى تُكتب**: ٥٠٠ms من آخر تغيير (بدل ٢٠٠٠ في `SalesInvoiceEditor`) ·
  `visibilitychange → hidden` (الحدّ الأخير المضمون) · مغادرة المسار داخل
  التطبيق (تفكيك المكوّن). **لا `beforeunload` أبداً** — معاملات IndexedDB
  المُنشأة في معالج الإغلاق لا تكتمل، والصفحة قد تُسقَط بلا أي حدث. الكتابة
  عبر `db.transaction('rw', ...)` تنادي `Dexie.currentTransaction.idbtrans.commit()`
  صراحةً — **Dexie لا تكشف `IDBTransaction.commit()` افتراضياً**، فبلا هذا
  الاستدعاء تنتظر المعاملة أحداثاً معلَّقة قد لا تُتاح لها فرصة.
- **شرطان سقطا، وعلامة «لُمِس» حلّت محلّهما**: لا `status === "draft"` (مستند
  مرحَّل يُعدَّل ويُغادَر لا يفقد التعديل بلا سبب) ولا `lines.length > 0` (رأسٌ
  مكتوبٌ عملٌ حقيقي). «لُمِس» تُرفَع عند أوّل تعديل **مستخدم** — لا عند التعبئة
  البرمجية (تحميل مستند من الخادم). في `InvoiceForm.tsx` هي `dirtyRef` القائمة
  أصلاً (حارس التغييرات غير المحفوظة) لا حالة جديدة — نفس العلامة تخدم الغرضين.
- **الاستعادة تلقائية بلا لافتة تسأل**: المستند يُفتح وفيه ما كُتب، وفوقه شريط
  «استُعيدت مسودةٌ غير محفوظة (HH:mm)» وزرّ «تراجع». ثلاثة أحكام
  (`evaluateDraftRestore`): ختما تعديل المستند (لحظة بدء المسودة ولحظة العودة)
  متطابقان ⇒ استعادة؛ الخادم أحدث ⇒ عرضٌ للاطّلاع بلا استعادة تلقائية (تعارض
  يحسمه المستخدم)؛ المستند مرحَّل ⇒ اطّلاعٌ فقط دائماً. **الحفظ والاستعادة
  حكمان منفصلان** — مرحَّلٌ لُمِس يُحفَظ ولا يُستعاد تلقائياً.
- **متى تُمحى**: حفظٌ صريح ناجح · تجاهلٌ صريح (زرّ إلغاء بعد تأكيد الخروج دون
  حفظ) · تسجيل الخروج · مهلة الخمول (`IdleTimeoutGuard` تنادي `logoutUser()`
  نفسها) · مضي ٣٠ يوماً (`services/offline/documentDraftMaintenance.ts` —
  `sweepExpiredDocumentDrafts` تُشغَّل مرّة عند إقلاع `App.tsx`،
  `clearAllDocumentDrafts` من داخل `authService.logoutUser` — نقطة واحدة تغطي
  الخروج وانتهاء الخمول معاً، وتمسح `invoice_drafts` القديم أيضاً لنفس دافع
  الخصوصية على جهاز مشترك).
- **الجدول**: `document_drafts` في `services/offline/db.ts` (Dexie، إصدار ٤) —
  عامٌّ لكل نوع مستند، لا نسخة لكل شاشة كـ`invoice_drafts` القديم.

**ISSUE #119 (مواصفة #109 §§٧ · ٩) — فوق الخطّاف بلا كسر عقده:**
- **اليتامى**: شاشة «مستندٍ جديد» تسأل عن مسودّات أخرى لنفس الشركة والنوع
  (`docId` فارغ في كليهما — الفهرس `[tenant_id+doc_type]`) باستثناء مسودّة
  هذا التبويب نفسه (`selectOrphanDrafts`). كل يتيمٍ بتاريخه وسطر محتواه الأوّل
  (`draftPreviewLine` — تمثيلٌ نصّيّ ثابت للحمولة، لا تخمين حقلٍ دلاليّ:
  الحمولة تختلف شكلاً بين نوع مستندٍ وآخر ولا معرفة هنا بحقولها). النصّ نفسه
  بجمعٍ عربيّ صحيح (`orphanDraftsBannerText` — مفرد/مثنّى/جمع، لا نصّ مثنّىً
  ثابت لعددٍ متغيّر). عرضٌ فقط — بلا حذف، وبلا استعادة من هذا الشريط.
- **نفس المستند في تبويبين**: **لا دمج ولا «الأحدثُ يفوز» صامتاً**. كل كتابة
  تختم `tab_id`ـها، وكتابةٌ فوق ختمِ تبويبٍ **حيّ** آخر تُنذر توستاً («هذا
  المستند مفتوحٌ في نافذةٍ أخرى.») **مرّةً واحدة** لكل هويّة مسودّة ثم تمضي
  (`shouldWarnCrossTabWrite` في `documentDraft.ts` — القرار نقيّ، والحيويّة
  عبر `utils/tabLink.ts`: `subscribeTabPresence`/`isTabIdLive` فوق نفس آلية
  الحضور (`BroadcastChannel`) المستعملة أصلاً لـ«لديك أيضاً»، لا آليّة ثانية.
  الخطّاف يفتح القناة عند التركيب لا عند أوّل كتابة — الحضور يُبنى بتبادل
  `hello`/`who` غير متزامن فيحتاج الوقت الذي توفّره مهلة الكتابة (٥٠٠ms)).
- **مسودّة تأخّرت (`stale`)**: الشريط يعرض الختمين معاً («عُدِّل HH:mm،
  ومسودتُك HH:mm») بدل نصٍّ بلا فعل، وزرَّين — «استعرض مسودتي» (يطبّق
  `restoredBanner.payload` يدوياً عبر `onRestore` المستدعي نفسه، لا استعادةً
  صامتة؛ ومع تعديلٍ غير محفوظ على الشاشة يمرّ بالحارس والتحذير نفسهما اللذين
  يحرسان فتح اليتيم — `wouldOpeningOrphanClobberUnsavedWork` + `useConfirm` —
  فلا يستبدل عمل هذه الجلسة بلا سؤال) و«تجاهلها» (`discardDraft` — **لا حذف
  صامت في أي حال**؛ هذا تجاهلٌ صريح بضغطة).
- **يتيمٌ فُتح لا يعود بعد الحفظ (C2-2)**: «فتح» في شريط اليتامى
  (`components/shared/DocumentDraftBanners.tsx`) ينسخ الحمولة إلى الشاشة ولا يمحو
  صفَّ اليتيم — فكان يعود في الشريط بعد حفظ ما كُتب منه، ويُحفَظ مرّتين. صار
  يمرّ عبر `openOrphanDraft` في الخطّاف فيُسجَّل «مفتوحاً»، و`discardDraft` التالي
  (حفظٌ صريحٌ ناجح في كل المحرِّرات، أو تجاهلٌ صريح) يمحوه مع مسودّة الهويّة —
  القاعدة في `utils/documentDraft.ts` (`draftKeysToDiscard`): **آخرُ يتيمٍ مفتوحٍ
  وحده**، ويتيمٌ استُبدل بآخر قبل الحفظ يبقى. القاعدة في الخطّاف فلا يُمسّ أيٌّ
  من المحرِّرات الخمسة والعشرين.

**ISSUE #120 (مواصفة #109 §§٦ · ١٠) — الحارسُ مقلوب:**
- `InvoiceForm.tsx` وحده يحمل الحارس المشروط: `beforeunload` يعترض **فقط** حين
  `draftSaveFailed` — «حاوِلِ الحفظَ أوّلاً، ولا تعترض إلّا إن فشل». طالما
  IndexedDB متاحة لا يظهر عملياً أبداً، وهو المقصود (حوارٌ يظهر كلّ مرّة يُعلِّم
  تجاهلَه). ومعه **لافتةٌ لاصقة** (`draft-save-failed-banner`) تظهر لحظةَ الفشل
  لا عند المغادرة وحدها.
- **`SalesInvoiceEditor.tsx` و`ImportDocumentScreen.tsx` تحتفظان بحارسهما غير
  المشروط عمداً** حتى تنضمّا إلى الخطّاف (issue #121): بلا محاولةِ حفظٍ فعلية
  لا معنى لشرط «إن فشل»، وحذفُ الحارس قبلها يستبدل حواراً مزعجاً **بضياعٍ
  صامت**. تعليقٌ في كلٍّ منهما يقول ذلك.
- الاختبار لا يعتمد على حوار المتصفّح (متقلّبٌ تحت الأتمتة) بل يُرسل حدث
  `beforeunload` صناعياً ويقرأ `defaultPrevented` — والفشلُ يُصطنَع بتعطيل
  `IDBObjectStore.put` لمخزن `document_drafts` وحده من جانب الاختبار، بلا
  مِقبض اختبارٍ في كود الإنتاج.

**ISSUE #121 — المستهلكون (٢٤ محرِّراً؛ الدفعات الأربع):** `InvoiceForm.tsx` (فاتورة
الشراء) · `SalesInvoiceEditor.tsx` (فاتورة البيع) · `PriceOfferForm.tsx` ·
`PurchaseRFQForm.tsx` · `SalesCustomerPaymentsPage.tsx` ·
`NewSupplierPaymentModal.tsx` · `ExpenseVouchersPage.tsx` ·
`RevenueVouchersPage.tsx` · `AccountingJournalEntryPage.tsx` ·
`SalesReturnEditor.tsx` · `PurchaseReturnEditor.tsx` · `SalesQuotationsPage.tsx` ·
`SalesOrdersPage.tsx` · `DeliveryNotesPage.tsx` · `CreditDebitNotesPage.tsx` ·
`GoodsReceiptsPage.tsx` · `OldInvoiceFormModal.tsx` · `StocktakePage.tsx` ·
`WarehouseTransferPage.tsx` · `ServiceOrderIntakeModal.tsx` ·
`WarrantyCardModal.tsx` · `ContractsPage.tsx` · `ItemForm.tsx` ·
`PartnerEditorModal.tsx`.

**سند القبض ومرتجع البيع (الخيار A):** بعد اختيار العميل في `NewPaymentModal`،
وعند فتح توزيع سندٍ قائم عبر `PaymentAllocationModal`، يُجلب `getPartnerBalance`
ويُعرض رصيد الدفتر بصيغة «على العميل» أو «للعميل» أو «الرصيد متوازن». الاستجابة
المتأخرة لعميلٍ غادره المستخدم لا تغيّر المعروض، والفشل يترك زر «إعادة المحاولة»؛
والفواتير ذات `invoice_kind='sale_return'` تُستبعد دفاعياً من منتقيات التوزيع.

**و٢٥ محرِّراً استُثنيت بقرار** لا بإهمال: الصفقةُ ورحلةُ الشحنة تحفظان خادمياً
بـ`PATCH` فوريّ (مشكلتُهما معكوسة — تُثبِّتان أثراً لم يُطلَب)؛ وورشةُ الشيكات
والمطابقةُ ومستندُ أمر الصيانة كلُّ إجراءٍ فيها نداءٌ فوريّ بلا حالةٍ متراكمة؛
والأرصدةُ الافتتاحية لها «حفظ مسودة» خادميّ؛ والبقيّةُ نماذجُ صغيرة.

- **الإغلاقُ بلا سؤال ليس تجاهلاً صريحاً**: لا تمحُ المسودّة على `Esc` أو نقرةٍ
  خارج الإطار أو زرّ «إلغاء». السابقةُ الوحيدة التي تمحو عند الإلغاء
  (`InvoiceForm.guardedCancel`) تفعل ذلك **بعد تأكيدٍ صريح**.
- **الشاشةُ ذاتُ موضعَي تصفيرٍ تلقائيَّين تحتاج حارساً لا يُستهلَك**، ويُستهلَك
  بيد المستخدم وحدها — وإلّا فُرِّغ النموذج فوق مسودّةٍ استُعيدت للتوّ.
- **شاشةٌ لها موضعا تصفيرٍ تلقائيّان تحتاج حارساً لا يُستهلَك**: صفحةُ القيد
  تُصفَّر من محمّلها غير المتزامن **ومن** `useRecordNavigation`، وكلاهما يصل بعد
  قراءة المسودّة. حارسٌ لمرّةٍ واحدة يستهلكه أوّلُهما فيكتب الثاني فوق المسودّة
  — والنتيجةُ شريطُ «استُعيدت» فوق نموذجٍ فارغ. الاستهلاكُ في يد المستخدم وحدها.
- **سبعةُ نماذج كانت بلا `updated_at`** (`JournalHeader` و`Partner` و`Product`
  و`Stocktake` و`GoodsReceipt` و`DeliveryOrder` و`CreditDebitNote`) — ففحصُ
  «تغيّر المستند بعد مسودتك» كان ساقطاً عن شاشاتها السبع (`docUpdatedAt: null`).
  أُضيف الحقل (`auto_now`) وكُشف في مُسلسِلاتها ووُصِل. **والختمُ لا يتحرّك وحده
  على كلّ كتابة**: `save(update_fields=[…])` لا يكتبه ما لم يُسمَّ، و`.update()`
  و`bulk_update` لا يمرّان بـ`auto_now` أصلاً — كاتبٌ جديد يغيّر حقلاً ظاهراً في
  المحرِّر يسمّي `updated_at` أو يكتبه صراحةً (نمط `inventory/services.py` —
  `_push_family_fields_to_siblings`). وكتاباتُ الرصيد والكلفة
  (`record_stock_movement`) لا تحرّكه عمداً: ليست تعديلاً على الكرت.
- **فاتورة البيع لم تُضَف إليها المسودّة — أُصلحت مسودّتُها**: آليّتُها الخاصة
  (`db.invoice_drafts`) كانت تُعرَض استعادتُها للجديدة وحدها، بمفتاحٍ واحدٍ
  لكلّها، وتُلقي الرأسَ بلا بنود. حُذفت كاملةً.
- **`SalesInvoiceSerializer` كان لا يكشف `updated_at`** — فسقط فحصُ «تغيّر
  المستند بعد مسودتك» عن أكثرِ الشاشات استعمالاً. كُشف ووُصِل.
- **علامةُ «لُمِس» حالةٌ لا مرجع** في الشاشات التي تشتقّها من الحمولة: رفعُها
  داخل أثرٍ يجري **بعد** الرسم يُبقي `isTouched` كاذبةً في الرسمة التي كان يجب
  أن تُجدوِل الكتابة — فيضيع تعديلٌ واحدٌ وحيد ثمّ مغادرة.
- **الطلبيةُ المقفلة لا تحفظ مسودّة**: بعد أوّل إرسالٍ لا مسارَ حفظٍ خادميّ لها
  أصلاً (زرّ التخزين معطَّل) — مسودّةٌ عندها تَعِد بما لا يوجد.

**فاتورة الشراء أول مستهلك** (`InvoiceForm.tsx`): الحمولة كائنٌ خفيف
(`{ formData, dealInfo, installments, installmentPlanEnabled }`) يكفي لإعادة
بناء الشاشة عبر `onRestore` — لا صلة بحمولة الحفظ الخادمية التي يبنيها
`handleSave` بنفسه (المسودة نصٌّ محلي لا مستندٌ خادميّ نصفي). مؤشّرٌ دائم
«مسودة محلية · حُفظ HH:mm» بجانب حالة المستند كي لا يضغط المستخدم «حفظ»
احتياطاً كل دقيقة.

**دَينٌ معلوم**: كل محرِّر آخر (٤٨ شاشة) لم يُطبَّق عليه بعد — الترتيب محسوم
أعلاه. و`SalesInvoiceEditor` **لم يُعاد بناؤه على الخطّاف المشترك في هذه
الجولة** رغم عيوبه الثلاثة الموثّقة في issue #109 (مسارٌ أعمى، مفتاحٌ واحد
لكل الفواتير الجديدة، رأسٌ بلا بنود يُلقى) — تلك جراحةٌ مستقلة (issue #121).
`useDocumentDraft`/`documentDraft.ts` مستقلّان تماماً عن كوده القائم فلا
تعارض بين الاثنين حتى إعادة البناء.

البراهين: `frontend_v2/utils/documentDraft.test.ts` (وحدة القرار — المفاتيح،
«لُمِس»، أهليّة الاستعادة، مكنسة ٣٠ يوماً، اليتامى، إنذار التبويبين) ·
`frontend_v2/e2e/document-draft-recovery.spec.ts`
(الرحلة الأمّ: كتابة ← إخفاء التبويب ← إعادة تحميل ← الشريط ظاهر والمحتوى
موجود ← تراجع ← نظيف؛ وشركتان — مسودة شركة لا تظهر في أخرى؛ والخروج يمحو).

## صفحات الإعدادات — فهرسُ بطاقاتٍ يُفتح واحدُها (#75/#69)

«صفحة كبيرة غير منظّمة… أوّل ما أفوت يكون بس عناوين الإعدادات، ولمّا أكبس على واحد
يبيّن اللي تحته». الإعداداتُ العامّة (`components/SettingsPage.tsx`) وإعداداتُ المبيعات
(`components/sales/SalesSettingsPage.tsx`) والشراء (`components/procurement/PurchaseSettingsPage.tsx`)
تمرّ كلُّها بمكوّنٍ واحد: `components/settings/SettingsIndex.tsx` (`SettingsIndex`).

- **الدخولُ بطاقاتٌ وبحث**، والبحثُ في `utils/settingsIndex.ts` (`filterSettingsSections`)
  يطابق العنوانَ والوصفَ **وأسماءَ الحقول** (`keywords`) ويتسامح في الهمزات والتاء
  المربوطة والتشكيل؛ Enter على نتيجةٍ وحيدة يفتحها.
- **القسمُ المفتوح في الرابط** (`?section=` — `SETTINGS_SECTION_PARAM`): رجوعُ المتصفّح يعيد
  الفهرس، والرابطُ يُرسَل. و`/settings#my-plan` (حارسُ حدّ الخطّة) يُترجَم إلى `?section=plan`.
- **الأقسامُ مركَّبةٌ مخفيّةٌ** وهي مغلقة، إلا `lazy` (ثوابتُ المجموعة داخل بطاقة «الشركة»):
  تعديلٌ لم يُحفظ لا يضيع بالتنقّل بين الأقسام قبل «حفظ» الشاشة، وحقولُها كلُّها باقيةٌ لإحصاء
  التكافؤ (`e2e/feature-parity-census.spec.ts`). لا أكورديون: `CollapsibleSection` ممنوعٌ
  (`docs/ui_density_rules.md`).
- **بطاقاتُ الشاشات المستقلّة** (`to`) في الإعدادات العامّة — المبيعات، الشراء، المتجر،
  الصلاحيات، دخول الدعم، و«الشركة» بـ`admin.settings.manage` — تظهر بشرط الشريط الجانبي
  نفسِه (`permForView` + `moduleAllowsView` + `templateHidesView`) فلا تقود بطاقةٌ إلى «لا صلاحية».

يحرسه `e2e/settings-index.spec.ts` و`utils/settingsIndex.test.ts`.

## التحقق

```bash
cd frontend_v2
npx tsc --noEmit     # لا يفحص JSX props — انظر القاعدة 1
npm test             # اختبارات utils
npm run lint         # يمنع alert/confirm/prompt المتصفح
npm run build
```

## الاعتماديات

**يعتمد على:** كل الـAPI تحت `/api/` — الفهرس الكامل في `docs/API_INDEX.md`.
