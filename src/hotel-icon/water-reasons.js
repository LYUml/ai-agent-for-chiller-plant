// Action names come from the Hotel ICON supervisor and its recommendation history.
const labels = new Map();
function label(actions, reason) {
  for (const action of actions.split(' ')) labels.set(action, reason);
}

label('locked_existing_window hold_stable_target_across_window', '仍在当前控制时段，维持该时段的供水目标');
label('raise_chwr_low', '回水温度偏低，策略建议调高供水设定');
label('lower_chwr_high lower_immediate_high_chwr lower_chwr_over_13', '回水温度偏高，策略建议降低供水设定');
label('lower_chwr_rising', '回水温度持续上升，策略建议降低供水设定');
label('hold_raise_blocked_by_chwr_rising night_raise_blocked_chwr_trend', '回水温度走势不满足升温条件，暂缓调高设定');
label('hold_raise_blocked_by_future_chwr night_raise_blocked_estimated_chwr cool_mode_raise_blocked_estimated_chwr cool_mode_retry_blocked_estimated_chwr hot_mode_retry_blocked_estimated_chwr hot_mode_raise_blocked_estimated_chwr', '预计调高供水设定后回水温度会偏高，暂缓升温');
label('hold_raise_blocked_by_high_util', '机组利用率偏高，暂缓调高供水设定');
label('hold_raise_blocked_by_forecast_high_util', '预计机组利用率偏高，暂缓调高供水设定');
label('hold_raise_locked_after_capacity_downshift', '刚减少运行容量，暂缓调高供水设定');
label('hold_raise_blocked_by_chiller_stage_activity hold_chwst_deferred_for_chiller_action hold_chwst_target_for_forced_upstage safety_lowering_deferred_for_upstage', '优先处理机组切换，暂缓调温');
label('hold_deadband', '回水温度在控制范围内，维持供水设定');
label('hold_lower_check hold_raise_check raise_waiting_confirmation night_pressure_waiting_confirmation', '等待后续读数确认温度变化，暂时维持设定');
label('hold_bidirectional_4h_lock hold_bidirectional_dwell raise_blocked_by_bidirectional_hold hold_raise_locked hold_recent_raise hold_recent_raise_to_8', '距离上次调温的时间不足，维持设定');
label('hold_raise_at_max_sp', '供水设定已到上限');
label('hold_lower_at_min_sp', '供水设定已到下限');
label('hold_daily_safety_lock_7 raise_blocked_safety_lock_7', '当日保护规则要求维持 7°C');
label('raise_blocked_daily_limit', '已达当日升温限制');
label('raise_blocked_outside_19_02_window raise_blocked_until_night_window', '当前不在允许升温的夜间时段');
label('night_raise_blocked_current_chwr', '当前回水温度不满足夜间升温条件');
label('night_rapid_rise_warning_during_hold', '维持设定期间出现快速升温预警');
label('forecast_chwr_high_hold_stable_target', '预计回水温度偏高，本时段先维持目标');
label('forecast_safety_lowered', '预测触发保护条件，降低供水目标');
label('safety_lowered safety_fallback_minimum', '保护条件已触发，采用较低供水目标');
label('highest_safe_candidate', '采用符合保护条件的最高候选设定');
label('fallback_missing_forecast', '缺少预测数据，采用备用设定');
label('one_large_capacity_pressure_relief mild_weather_lower_first', '单台大机供冷有压力，先降低供水设定');
label('mild_weather_high_load_raise_hold', '温和天气下负荷偏高，暂缓升温');
label('terminal_near_hot_blocks_raise terminal_hot_lower', '末端温度偏高，需保障供冷');
label('terminal_cold_safe_raise', '末端温度偏低，满足升温条件');
label('hold_no_current_chws hold_no_chwr', '缺少控制所需的水温读数，维持设定');
label('inherit_field_8 night_inherit_field_7 hot_mode_inherit_field_7 hot_mode_retry_hold_field_7 hot_mode_migrated_legacy_default_to_field_7 initialized_from_field_chws_sp synced_from_field_chws_sp corrected_field_chws_sp_without_lock', '策略沿用现场设定记录');
label('initialized_from_current_chws', '以当前供水温度初始化设定');
label('hold_8_across_window two_level_window_default_8', '本控制时段采用 8°C 目标');
label('night_low_chwr_raise_to_8 night_low_chwr_safe_raise_to_8 night_low_chwr_safe_raise_to_7_5', '夜间回水温度低，满足调高设定的条件');
label('cool_mode_safe_raise_to_7_5 cool_mode_safe_raise_to_8 cool_mode_safe_retry_raise_to_8 cool_mode_safe_retry_raise_to_7_5 hot_mode_safe_retry_raise_to_8 hot_mode_safe_retry_raise_to_7_5', '策略已核对升温条件，允许调高供水设定');
label('hold init', '本次策略维持供水目标，未记录具体触发条件');

export function waterReason(row) {
  if (row.chwst_action_deferred_for_chiller) return '优先处理机组切换，暂缓调温';
  return labels.get(row.chws_sp_action) ?? '该次记录未提供可解释的水温原因';
}
