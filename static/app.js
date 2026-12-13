const DAY_NAMES = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

const CUISINES = [
  'Italian', 'Mexican', 'Asian', 'Indian', 'Mediterranean',
  'American', 'Thai', 'Japanese', 'Chinese', 'Greek',
  'Middle Eastern', 'French',
];

// Proteins are loaded from the database — see loadProteinInventory()

function proteinEmoji(value) {
  // Fallback for use outside Alpine context (e.g. month view tooltips)
  return '';
}

function app() {
  return {
    // ── Navigation ──────────────────────────────────────────
    tabs: [
      { id: 'week',      label: "Week",     short: "Week" },
      { id: 'library',   label: "Library",  short: "Meals" },
      { id: 'inventory', label: "Stock",    short: "Stock" },
      { id: 'month',     label: "Month",    short: "Month" },
      { id: 'settings',  label: "Settings", short: "⚙️" },
    ],
    activeTab: 'week',

    // ── Data ────────────────────────────────────────────────
    currentPlan: null,
    thisWeekStart: null,   // the actual current week's Sunday (for "Today" button)
    pastPlans: [],
    meals: [],
    settings: { gym_days: [], eat_out_days: [], ai_provider: 'anthropic', ai_key_configured: false, ai_base_url: '', ai_model_anthropic: '', ai_model_openai: '', ai_model_openai_compatible: '', custom_instructions: '' },

    // ── Week notes ──────────────────────────────────────────
    weekNotes: '',
    weekNotesSaved: false,

    // ── AI ───────────────────────────────────────────────────
    aiLoading: false,
    aiError: null,
    aiSuccess: false,
    aiConfigured: null,   // null = unknown, true = ready, false = not configured/disabled
    aiProvider: null,     // "anthropic" | "openai" | "openai_compatible" | "none" | null

    // ── Settings UI ─────────────────────────────────────────
    settingsSaving: false,
    settingsSaved: false,
    aiKeyInput: '',
    aiKeySaving: false,
    aiKeySaved: false,

    // ── Clear week ──────────────────────────────────────────
    confirmClearOpen: false,
    clearingWeek: false,

    // ── AI generate confirm ──────────────────────────────────
    confirmAIOpen: false,
    pendingAIMode: null,
    aiKeepFilled: true,

    // ── Day editor ──────────────────────────────────────────
    dayEditorOpen: false,
    editingDay: null,
    editDayForm: { day_type: 'skip', meal_id: null, meal_name: '', custom_name: '', notes: '', carry_forward: false },
    mealPickerSearch: '',
    daySaving: false,

    // ── Meal editor ─────────────────────────────────────────
    mealEditorOpen: false,
    addingFromDayEditor: false,
    editingMeal: null,
    mealForm: { name: '', meal_type: 'home_cooked', notes: '', recipe_url: '', has_leftovers: false, easy_to_make: false, shared_ingredients: '', protein: '', cuisine: '', frozen_quantity: 0, protein_servings: 1 },
    mealSearch: '',
    mealTypeFilter: '',
    mealSaving: false,
    proteinInventory: [],
    cuisines: CUISINES,

    // ── Inventory & Shopping ──────────────────────────────────
    shoppingList: null,
    shoppingListLoading: false,
    addProteinForm: { protein_name: '', display_name: '', emoji: '', group: 'meat', unit: 'servings' },
    addProteinOpen: false,
    editProteinName: null,
    editProteinForm: { emoji: '', group: 'meat' },

    // ── Month view ──────────────────────────────────────────
    monthYear: new Date().getFullYear(),
    monthMonth: new Date().getMonth(),   // 0-indexed
    monthPlanDetails: {},                // plan_id → full WeeklyPlanOut (cache)
    monthLoading: false,

    // ── Init ────────────────────────────────────────────────
    async init() {
      // Restore tab from URL hash (e.g. #library)
      const validIds = this.tabs.map(t => t.id);
      const hash = window.location.hash.replace('#', '');
      if (validIds.includes(hash)) this.activeTab = hash;

      await Promise.all([
        this.loadCurrentPlan(),
        this.loadMeals(),
        this.loadSettings(),
        this.loadAIStatus(),
        this.loadProteinInventory(),
      ]);

      // Load tab-specific data if we restored a non-default tab
      if (this.activeTab === 'month') this.loadMonthData();

      // Handle browser back/forward
      window.addEventListener('hashchange', () => {
        const id = window.location.hash.replace('#', '');
        if (validIds.includes(id) && id !== this.activeTab) {
          this.switchTab(id, true);
        }
      });
    },

    // ── API helpers ─────────────────────────────────────────
    async api(method, path, body) {
      const opts = { method, headers: { 'Content-Type': 'application/json' } };
      if (body !== undefined) opts.body = JSON.stringify(body);
      const res = await fetch('/api' + path, opts);
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(err.detail || res.statusText);
      }
      if (res.status === 204) return null;
      return res.json();
    },

    handleError(msg, e) {
      alert(msg + ': ' + e.message);
    },

    // ── Loaders ─────────────────────────────────────────────
    async loadCurrentPlan() {
      this.currentPlan = await this.api('GET', '/plans/current');
      this.thisWeekStart = this.currentPlan?.week_start ?? null;
      this.weekNotes = this.currentPlan?.notes ?? '';
    },

    async goToWeek(weekStart) {
      this.currentPlan = await this.api('GET', `/plans/week/${weekStart}`);
      this.weekNotes = this.currentPlan?.notes ?? '';
    },

    async prevWeek() {
      const d = new Date(this.currentPlan.week_start + 'T00:00:00');
      d.setDate(d.getDate() - 7);
      await this.goToWeek(d.toISOString().split('T')[0]);
    },

    async nextWeek() {
      const d = new Date(this.currentPlan.week_start + 'T00:00:00');
      d.setDate(d.getDate() + 7);
      await this.goToWeek(d.toISOString().split('T')[0]);
    },

    isThisWeek() {
      return this.currentPlan?.week_start === this.thisWeekStart;
    },

    async goToThisWeek() {
      await this.goToWeek(this.thisWeekStart);
    },

    async switchTab(id, fromHash = false) {
      this.activeTab = id;
      if (!fromHash) window.location.hash = id;
      if (id === 'library') this.loadMeals();
      if (id === 'inventory') this.loadProteinInventory();
      if (id === 'month') this.loadMonthData();
    },

    async clearWeek() {
      if (!this.currentPlan) return;
      this.clearingWeek = true;
      try {
        const weekStart = this.currentPlan.week_start;
        await this.api('DELETE', `/plans/${this.currentPlan.id}`);
        this.currentPlan = await this.api('GET', `/plans/week/${weekStart}`);
        this.loadMeals(); // refresh times_used counts
      } finally {
        this.clearingWeek = false;
        this.confirmClearOpen = false;
      }
    },

    async loadMeals() {
      this.meals = await this.api('GET', '/meals?active_only=true');
    },

    async loadSettings() {
      this.settings = await this.api('GET', '/settings');
    },

    async loadMonthData() {
      this.monthLoading = true;
      try {
        this.pastPlans = await this.api('GET', '/plans');
        const visibleWeekStarts = new Set(
          this.monthCalendarWeeks().map(week => week[0])
        );
        const toLoad = this.pastPlans.filter(p =>
          visibleWeekStarts.has(p.week_start) &&
          p.week_start !== this.currentPlan?.week_start &&
          !this.monthPlanDetails[p.id]
        );
        await Promise.all(toLoad.map(async p => {
          const detail = await this.api('GET', `/plans/${p.id}`);
          this.monthPlanDetails = { ...this.monthPlanDetails, [p.id]: detail };
        }));
      } finally {
        this.monthLoading = false;
      }
    },

    async loadAIStatus() {
      try {
        const status = await this.api('GET', '/ai/status');
        this.aiConfigured = status.configured;
        this.aiProvider = status.provider;
      } catch {
        this.aiConfigured = false;
        this.aiProvider = null;
      }
    },

    // ── Today helpers ────────────────────────────────────────
    todayDow() {
      return new Date().getDay();
    },

    todayPlanDay() {
      if (!this.currentPlan) return null;
      return this.sortedDays(this.currentPlan).find(d => d.day_of_week === this.todayDow()) || null;
    },

    dayDateFull(weekStart, dow) {
      if (!weekStart) return '';
      const d = new Date(weekStart + 'T00:00:00');
      d.setDate(d.getDate() + dow);
      return d.toLocaleDateString('en-CA');
    },

    weekNumber(weekStart) {
      if (!weekStart) return '';
      const d = new Date(weekStart + 'T00:00:00');
      d.setHours(0, 0, 0, 0);
      d.setDate(d.getDate() + 3 - ((d.getDay() + 6) % 7));
      const week1 = new Date(d.getFullYear(), 0, 4);
      return 1 + Math.round(((d.getTime() - week1.getTime()) / 86400000 - 3 + ((week1.getDay() + 6) % 7)) / 7);
    },

    // ── Week helpers ─────────────────────────────────────────
    weekLabel(weekStart) {
      if (!weekStart) return '';
      const d = new Date(weekStart + 'T00:00:00');
      const end = new Date(d);
      end.setDate(end.getDate() + 6);
      const fmt = (dt) => dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
      return `${fmt(d)} – ${fmt(end)}`;
    },

    sortedDays(plan) {
      if (!plan || !plan.days) return [];
      const days = [...plan.days].sort((a, b) => a.day_of_week - b.day_of_week);
      // ensure all 7 days exist as stubs
      const map = Object.fromEntries(days.map(d => [d.day_of_week, d]));
      return Array.from({ length: 7 }, (_, i) => map[i] || { day_of_week: i, day_type: 'skip', meal: null, notes: '', custom_name: '' });
    },

    dayName(dow) {
      return DAY_NAMES[dow] || '';
    },

    dayDateStr(weekStart, dow) {
      if (!weekStart) return '';
      const d = new Date(weekStart + 'T00:00:00');
      d.setDate(d.getDate() + dow);
      return `${d.getMonth() + 1}/${d.getDate()}`;
    },

    dayIcon(day) {
      if (!day) return '';
      if (day.day_type === 'home_cooked') return '🍳';
      if (day.day_type === 'eat_out') return '🍽️';
      return '—';
    },

    dayCardClass(day) {
      if (!day) return 'border-gray-200';
      const isGym = this.settings.gym_days.includes(day.day_of_week);
      const bg = isGym ? 'bg-yellow-50' : '';
      if (day.day_type === 'home_cooked') return `border-green-300 ${bg}`;
      if (day.day_type === 'eat_out') return `border-blue-300 ${bg}`;
      if (day.day_type === 'skip' && day.custom_name) return `border-orange-300 ${bg}`;
      return isGym ? `border-yellow-200 ${bg}` : 'border-gray-200 opacity-60';
    },

    dayShortLabel(day) {
      if (!day) return '—';
      if (day.day_type === 'home_cooked') return day.meal ? day.meal.name : 'Home cooked';
      if (day.day_type === 'eat_out') return day.custom_name || 'Eat out';
      if (day.day_type === 'skip') return day.custom_name || '—';
      return '—';
    },

    // ── Meal helpers ─────────────────────────────────────────
    filteredMeals() {
      const q = this.mealSearch.toLowerCase();
      const t = this.mealTypeFilter;
      return this.meals.filter(m =>
        (!q || m.name.toLowerCase().includes(q)) &&
        (!t || m.meal_type === t)
      );
    },

    mealCardClass(type) {
      return {
        home_cooked: 'border-green-300',
        eat_out:     'border-blue-300',
        frozen:      'border-cyan-300',
        other:       'border-orange-300',
      }[type] || 'border-gray-200';
    },

    filteredPickerMeals() {
      const q = this.mealPickerSearch.toLowerCase();
      return this.meals
        .filter(m => m.meal_type === 'home_cooked' || m.meal_type === 'other' || m.meal_type === 'frozen')
        .filter(m => !q || m.name.toLowerCase().includes(q));
    },

    filteredEatOutMeals() {
      return this.meals.filter(m => m.meal_type === 'eat_out');
    },

    mealTypeLabel(t) {
      return { home_cooked: 'Home cooked', eat_out: 'Eat out', other: 'Other', frozen: 'Frozen' }[t] || t;
    },

    mealTypeClass(t) {
      return {
        home_cooked: 'bg-green-100 text-green-700',
        eat_out: 'bg-blue-100 text-blue-700',
        other: 'bg-orange-100 text-orange-700',
        frozen: 'bg-cyan-100 text-cyan-700',
      }[t] || 'bg-gray-100 text-gray-600';
    },

    proteinChipClass(group) {
      return group === 'meat'
        ? 'bg-red-100 text-red-700'
        : 'bg-teal-100 text-teal-700';
    },

    proteinInfo(value) {
      const p = this.proteinInventory.find(p => p.protein_name === value);
      if (!p) return null;
      return { value: p.protein_name, emoji: p.emoji, group: p.group };
    },

    // ── Day editor ──────────────────────────────────────────
    setEditDayType(v) {
      if (this.editDayForm.day_type !== v) {
        this.editDayForm.custom_name = '';
      }
      this.editDayForm.day_type = v;
    },

    openDayEditor(day) {
      this.editingDay = day;
      this.mealPickerSearch = '';
      this.editDayForm = {
        day_type: day.day_type || 'skip',
        meal_id: day.meal_id || null,
        meal_name: day.meal ? day.meal.name : '',
        custom_name: day.custom_name || '',
        notes: day.notes || '',
        carry_forward: day.carry_forward || false,
      };
      this.dayEditorOpen = true;
    },

    async saveDay() {
      if (!this.currentPlan || !this.editingDay) return;
      this.daySaving = true;
      try {
        const dow = this.editingDay.day_of_week;
        const updated = await this.api(
          'PUT',
          `/plans/${this.currentPlan.id}/days/${dow}`,
          {
            day_type: this.editDayForm.day_type,
            meal_id: this.editDayForm.day_type === 'home_cooked' ? this.editDayForm.meal_id : null,
            custom_name: this.editDayForm.custom_name,
            notes: this.editDayForm.notes,
            carry_forward: this.editDayForm.carry_forward,
          }
        );
        // auto-add new eat-out places to the meal library
        if (this.editDayForm.day_type === 'eat_out') {
          const name = this.editDayForm.custom_name.trim();
          const exists = this.meals.some(m => m.meal_type === 'eat_out' && m.name.toLowerCase() === name.toLowerCase());
          if (name && !exists) {
            await this.api('POST', '/meals', { name, meal_type: 'eat_out', notes: '', recipe_url: '', has_leftovers: false, easy_to_make: false, shared_ingredients: '', protein: '' });
            await this.loadMeals();
          }
        }
        // update the local plan
        const idx = this.currentPlan.days.findIndex(d => d.day_of_week === dow);
        if (idx >= 0) {
          this.currentPlan.days[idx] = updated;
        } else {
          this.currentPlan.days.push(updated);
        }
        this.dayEditorOpen = false;
        this.loadMeals(); // refresh times_used counts
      } catch (e) {
        this.handleError('Failed to save', e);
      } finally {
        this.daySaving = false;
      }
    },

    // ── Meal editor ─────────────────────────────────────────
    openMealEditor(meal) {
      this.editingMeal = meal;
      this.mealForm = meal
        ? { ...meal }
        : { name: '', meal_type: 'home_cooked', notes: '', recipe_url: '', has_leftovers: false, easy_to_make: false, shared_ingredients: '', protein: '', cuisine: '', frozen_quantity: 0, protein_servings: 1 };
      this.mealEditorOpen = true;
    },

    openMealEditorFromDayEditor() {
      this.addingFromDayEditor = true;
      this.editingMeal = null;
      this.mealForm = { name: this.mealPickerSearch, meal_type: 'home_cooked', notes: '', recipe_url: '', has_leftovers: false, easy_to_make: false, shared_ingredients: '', protein: '', cuisine: '', frozen_quantity: 0, protein_servings: 1 };
      this.mealEditorOpen = true;
    },

    async saveMeal() {
      if (!this.mealForm.name.trim()) return;
      this.mealSaving = true;
      try {
        if (this.editingMeal) {
          const updated = await this.api('PUT', `/meals/${this.editingMeal.id}`, this.mealForm);
          const idx = this.meals.findIndex(m => m.id === updated.id);
          if (idx >= 0) this.meals[idx] = updated;
        } else {
          const created = await this.api('POST', '/meals', this.mealForm);
          this.meals.push(created);
          this.meals.sort((a, b) => a.name.localeCompare(b.name));
          if (this.addingFromDayEditor) {
            this.editDayForm.meal_id = created.id;
            this.editDayForm.meal_name = created.name;
            this.mealPickerSearch = '';
          }
        }
        this.mealEditorOpen = false;
        this.addingFromDayEditor = false;
      } catch (e) {
        this.handleError('Failed to save', e);
      } finally {
        this.mealSaving = false;
      }
    },

    async deleteMeal() {
      if (!this.editingMeal) return;
      if (!confirm(`Delete "${this.editingMeal.name}"? It will be removed from the library.`)) return;
      try {
        await this.api('DELETE', `/meals/${this.editingMeal.id}`);
        this.meals = this.meals.filter(m => m.id !== this.editingMeal.id);
        this.mealEditorOpen = false;
      } catch (e) {
        this.handleError('Failed to delete', e);
      }
    },

    // ── Week notes ───────────────────────────────────────────
    async saveWeekNotes() {
      if (!this.currentPlan) return;
      try {
        await this.api('PUT', `/plans/${this.currentPlan.id}/notes`, { notes: this.weekNotes });
        this.currentPlan.notes = this.weekNotes;
        this.weekNotesSaved = true;
        setTimeout(() => { this.weekNotesSaved = false; }, 2000);
      } catch { /* silent — notes are low priority */ }
    },

    // ── AI ───────────────────────────────────────────────────
    async generateAI(mode = 'mix') {
      if (!this.currentPlan) return;
      if (!this.aiConfigured) {
        this.switchTab('settings');
        return;
      }
      const days = this.currentPlan.days || [];
      this.aiKeepFilled = true;  // every run starts on "only fill empty days"
      // Ask whenever something is already set, so the keep/replace choice is always offered.
      if (this.currentPlan.ai_generated || days.some(d => this.isDayFilled(d))) {
        this.pendingAIMode = mode;
        this.confirmAIOpen = true;
        return;
      }
      await this.runGenerateAI(mode);
    },

    // Mirrors the backend's _is_filled: a day is planned if it has a meal or a name.
    isDayFilled(d) {
      return Boolean((d.day_type === 'home_cooked' && d.meal_id) || (d.custom_name && d.custom_name.trim()));
    },

    nothingToFill() {
      const days = (this.currentPlan && this.currentPlan.days) || [];
      return days.length === 7 && days.every(d => d.carry_forward || this.isDayFilled(d));
    },

    async confirmGenerateAI() {
      this.confirmAIOpen = false;
      await this.runGenerateAI(this.pendingAIMode);
    },

    async runGenerateAI(mode) {
      this.aiLoading = true;
      this.aiError = null;
      this.aiSuccess = false;
      try {
        const result = await this.api('POST', '/ai/generate', {
          week_start: this.currentPlan.week_start,
          existing_plan_id: this.currentPlan.id,
          mode,
          keep_filled: this.aiKeepFilled,
        });
        // reload the plan to get updated days with meal objects
        this.currentPlan = await this.api('GET', `/plans/${result.plan_id}`);
        this.aiSuccess = true;
        setTimeout(() => { this.aiSuccess = false; }, 5000);
      } catch (e) {
        this.aiError = e.message;
        // re-check status in case the key was removed
        await this.loadAIStatus();
      } finally {
        this.aiLoading = false;
      }
    },

    // ── Month view helpers ───────────────────────────────────
    monthLabel() {
      return new Date(this.monthYear, this.monthMonth, 1)
        .toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
    },

    prevMonth() {
      if (this.monthMonth === 0) { this.monthMonth = 11; this.monthYear--; }
      else { this.monthMonth--; }
      this.loadMonthData();
    },

    nextMonth() {
      if (this.monthMonth === 11) { this.monthMonth = 0; this.monthYear++; }
      else { this.monthMonth++; }
      this.loadMonthData();
    },

    monthCalendarWeeks() {
      const firstDay = new Date(this.monthYear, this.monthMonth, 1);
      const lastDay  = new Date(this.monthYear, this.monthMonth + 1, 0);
      const start = new Date(firstDay);
      start.setDate(start.getDate() - start.getDay());
      const fmt = d => d.toLocaleDateString('en-CA');
      const weeks = [];
      const d = new Date(start);
      while (true) {
        const week = [];
        for (let i = 0; i < 7; i++) { week.push(fmt(d)); d.setDate(d.getDate() + 1); }
        weeks.push(week);
        if (d > lastDay) break;
      }
      return weeks;
    },

    isCurrentMonth(dateStr) {
      const d = new Date(dateStr + 'T00:00:00');
      return d.getMonth() === this.monthMonth && d.getFullYear() === this.monthYear;
    },

    isToday(dateStr) {
      return dateStr === new Date().toLocaleDateString('en-CA');
    },

    planForDate(dateStr) {
      const d = new Date(dateStr + 'T00:00:00');
      d.setDate(d.getDate() - d.getDay());
      const weekStart = d.toLocaleDateString('en-CA');
      if (this.currentPlan?.week_start === weekStart) return this.currentPlan;
      return this.pastPlans.find(p => p.week_start === weekStart) || null;
    },

    dayForDate(dateStr) {
      const plan = this.planForDate(dateStr);
      if (!plan) return null;
      const full = plan.days ? plan : this.monthPlanDetails[plan.id];
      if (!full?.days) return null;
      const dow = new Date(dateStr + 'T00:00:00').getDay();
      return full.days.find(d => d.day_of_week === dow) || null;
    },

    async jumpToWeek(dateStr) {
      const d = new Date(dateStr + 'T00:00:00');
      d.setDate(d.getDate() - d.getDay());
      this.switchTab('week');
      await this.goToWeek(d.toLocaleDateString('en-CA'));
    },

    // ── Frozen quantity ────────────────────────────────────────
    async adjustFrozenQty(meal, delta) {
      try {
        const updated = await this.api('PATCH', `/meals/${meal.id}/frozen-quantity?delta=${delta}`);
        const idx = this.meals.findIndex(m => m.id === meal.id);
        if (idx >= 0) this.meals[idx] = updated;
      } catch (e) {
        this.handleError('Failed to adjust', e);
      }
    },

    // ── Protein inventory ────────────────────────────────────
    async loadProteinInventory() {
      this.proteinInventory = await this.api('GET', '/inventory/proteins');
    },

    async adjustProtein(proteinName, delta) {
      try {
        const updated = await this.api('PATCH', `/inventory/proteins/${encodeURIComponent(proteinName)}/adjust?delta=${delta}`);
        const idx = this.proteinInventory.findIndex(p => p.protein_name === proteinName);
        if (idx >= 0) this.proteinInventory[idx] = updated;
      } catch (e) {
        this.handleError('Failed to adjust', e);
      }
    },

    async saveNewProtein() {
      const f = this.addProteinForm;
      if (!f.protein_name.trim() || !f.display_name.trim()) return;
      try {
        const created = await this.api('POST', '/inventory/proteins', f);
        this.proteinInventory.push(created);
        this.proteinInventory.sort((a, b) => a.protein_name.localeCompare(b.protein_name));
        this.addProteinForm = { protein_name: '', display_name: '', emoji: '', group: 'meat', unit: 'servings' };
        this.addProteinOpen = false;
      } catch (e) {
        this.handleError('Failed to add', e);
      }
    },

    openEditProtein(p) {
      this.editProteinName = p.protein_name;
      this.editProteinForm = { emoji: p.emoji, group: p.group };
    },

    async saveEditProtein() {
      try {
        const updated = await this.api('PUT', `/inventory/proteins/${encodeURIComponent(this.editProteinName)}`, this.editProteinForm);
        const idx = this.proteinInventory.findIndex(p => p.protein_name === this.editProteinName);
        if (idx >= 0) this.proteinInventory[idx] = updated;
        this.editProteinName = null;
      } catch (e) {
        this.handleError('Failed to save', e);
      }
    },

    async deleteProtein(proteinName) {
      if (!confirm(`Remove "${proteinName}" from inventory?`)) return;
      try {
        await this.api('DELETE', `/inventory/proteins/${encodeURIComponent(proteinName)}`);
        this.proteinInventory = this.proteinInventory.filter(p => p.protein_name !== proteinName);
      } catch (e) {
        this.handleError('Failed to delete', e);
      }
    },

    // ── Shopping list ────────────────────────────────────────
    async loadShoppingList() {
      if (!this.currentPlan) return;
      this.shoppingListLoading = true;
      try {
        this.shoppingList = await this.api('GET', `/plans/${this.currentPlan.id}/shopping-list`);
      } catch (e) {
        this.handleError('Failed to load shopping list', e);
      } finally {
        this.shoppingListLoading = false;
      }
    },

    // ── Settings ─────────────────────────────────────────────
    toggleDay(field, idx) {
      const arr = [...this.settings[field]];
      const pos = arr.indexOf(idx);
      if (pos >= 0) arr.splice(pos, 1);
      else arr.push(idx);
      this.settings[field] = arr.sort((a, b) => a - b);
    },

    async saveSettings() {
      this.settingsSaving = true;
      this.settingsSaved = false;
      try {
        this.settings = await this.api('PUT', '/settings', {
          gym_days: this.settings.gym_days,
          eat_out_days: this.settings.eat_out_days,
          ai_provider: this.settings.ai_provider,
          ai_base_url: this.settings.ai_base_url,
          ai_model_anthropic: this.settings.ai_model_anthropic,
          ai_model_openai: this.settings.ai_model_openai,
          ai_model_openai_compatible: this.settings.ai_model_openai_compatible,
          custom_instructions: this.settings.custom_instructions,
        });
        await this.loadAIStatus();
        this.settingsSaved = true;
        setTimeout(() => { this.settingsSaved = false; }, 3000);
      } catch (e) {
        this.handleError('Failed to save settings', e);
      } finally {
        this.settingsSaving = false;
      }
    },

    async saveAiKey() {
      if (!this.aiKeyInput) return;
      this.aiKeySaving = true;
      this.aiKeySaved = false;
      try {
        const result = await this.api('PUT', '/settings', { ai_api_key: this.aiKeyInput });
        this.settings.ai_key_configured = result.ai_key_configured;
        this.aiKeyInput = '';
        this.aiKeySaved = true;
        setTimeout(() => { this.aiKeySaved = false; }, 3000);
        await this.loadAIStatus();
      } catch (e) {
        this.handleError('Failed to save API key', e);
      } finally {
        this.aiKeySaving = false;
      }
    },
  };
}
