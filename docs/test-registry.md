# Реестр тестов

Единственный список тестов сборки: строки `python3 <файл>` запускает `tools/run_tests.py`. Новый тест — строка-заголовок
`# …` и под ней команда `python3 <путь>`.

```bash
# Тест: skills/portfolio-data-loader/tests/test_netcache.py
python3 skills/portfolio-data-loader/tests/test_netcache.py

# Тест: skills/macro-ru-watcher/tests/test_build_macro.py
python3 skills/macro-ru-watcher/tests/test_build_macro.py

# Тест: skills/macro-ru-watcher/tests/test_save_inflation.py
python3 skills/macro-ru-watcher/tests/test_save_inflation.py

# Тест: skills/forecast-confidence-applier/tests/test_weighted_consensus.py
python3 skills/forecast-confidence-applier/tests/test_weighted_consensus.py

# Тест: skills/forecast-monitor/tests/test_monitor_alerts.py
python3 skills/forecast-monitor/tests/test_monitor_alerts.py

# Тест: skills/macro-forecast-chain/tests/test_coverage_report.py
python3 skills/macro-forecast-chain/tests/test_coverage_report.py

# Тест: skills/portfolio-coherence-audit/tests/test_build_coherence_bundle.py
python3 skills/portfolio-coherence-audit/tests/test_build_coherence_bundle.py

# Тест: skills/macro-forecast-chain/tests/test_compute_marginal_move.py
python3 skills/macro-forecast-chain/tests/test_compute_marginal_move.py

# Тест: skills/macro-forecast-chain/tests/test_scenario_weights.py
python3 skills/macro-forecast-chain/tests/test_scenario_weights.py

# Тест: skills/portfolio-scenario-stress/tests/test_compute_per_position.py
python3 skills/portfolio-scenario-stress/tests/test_compute_per_position.py

# Тест: skills/portfolio-scenario-stress/tests/test_input_contract.py
python3 skills/portfolio-scenario-stress/tests/test_input_contract.py

# Тест: skills/portfolio-scenario-stress/tests/test_reweight_stress.py
python3 skills/portfolio-scenario-stress/tests/test_reweight_stress.py

# Тест: skills/portfolio-scenario-stress/tests/test_compute_bond_carry.py
python3 skills/portfolio-scenario-stress/tests/test_compute_bond_carry.py

# Тест: skills/portfolio-scenario-stress/tests/test_compute_horizon_factors.py
python3 skills/portfolio-scenario-stress/tests/test_compute_horizon_factors.py

# Тест: skills/portfolio-scenario-stress/tests/test_migrate_v1_to_v2.py
python3 skills/portfolio-scenario-stress/tests/test_migrate_v1_to_v2.py

# Тест: skills/portfolio-scenario-stress/tests/test_build_stress_stub.py
python3 skills/portfolio-scenario-stress/tests/test_build_stress_stub.py

# Тест: skills/portfolio-scenario-stress/tests/test_assemble_stress.py
python3 skills/portfolio-scenario-stress/tests/test_assemble_stress.py

# Тест: skills/portfolio-scenario-stress/tests/test_stress_recalc.py
python3 skills/portfolio-scenario-stress/tests/test_stress_recalc.py

# Тест: skills/portfolio-scenario-stress/tests/test_stress_judgments.py
python3 skills/portfolio-scenario-stress/tests/test_stress_judgments.py

# Тест: skills/portfolio-scenario-stress/tests/test_stress_build.py
python3 skills/portfolio-scenario-stress/tests/test_stress_build.py

# Тест: skills/portfolio-scenario-stress/tests/test_horizon_grid.py
python3 skills/portfolio-scenario-stress/tests/test_horizon_grid.py

# Тест: skills/portfolio-scenario-stress/tests/test_compute_derived_fields.py
python3 skills/portfolio-scenario-stress/tests/test_compute_derived_fields.py

# Тест: skills/portfolio-scenario-stress/tests/test_basis_contract.py
python3 skills/portfolio-scenario-stress/tests/test_basis_contract.py

# Тест: skills/portfolio-scenario-stress/tests/test_compute_portfolio_aggregates.py
python3 skills/portfolio-scenario-stress/tests/test_compute_portfolio_aggregates.py

# Тест: skills/portfolio-scenario-stress/tests/test_normalize_stress.py
python3 skills/portfolio-scenario-stress/tests/test_normalize_stress.py

# Тест: skills/ru-portfolio-advisor/tests/test_constraint_engine.py
python3 skills/ru-portfolio-advisor/tests/test_constraint_engine.py

# Тест: skills/ru-portfolio-advisor/tests/test_sizing_to_target.py
python3 skills/ru-portfolio-advisor/tests/test_sizing_to_target.py

# Тест: tools/tests/test_rebalance_parity.py
python3 tools/tests/test_rebalance_parity.py

# Тест: tools/tests/test_plan_book_scenarios.py
python3 tools/tests/test_plan_book_scenarios.py

# Тест: tools/tests/test_plan_book_fuzz.py
python3 tools/tests/test_plan_book_fuzz.py

# Тест: tools/tests/test_plan_book_fund.py
python3 tools/tests/test_plan_book_fund.py

# Тест: tools/tests/test_plan_book_fund_fuzz.py
python3 tools/tests/test_plan_book_fund_fuzz.py

# Тест: skills/ru-portfolio-advisor/tests/test_reconcile_constraints.py
python3 skills/ru-portfolio-advisor/tests/test_reconcile_constraints.py

# Тест: tools/tests/test_monitor_limits.py
python3 tools/tests/test_monitor_limits.py

# Тест: tools/tests/test_bond_action.py
python3 tools/tests/test_bond_action.py

# Тест: tools/tests/test_issuer_feed_news.py
python3 tools/tests/test_issuer_feed_news.py
```
