"""Keep measurement completeness distinct from orchestration and cleanup failures."""
import json

def optional(path):return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}

def verified_salvage(case):
    value=optional(case/'salvage-assessment.json')
    return value.get('valid_observation') is True and value.get('orchestration_complete') is False and all(
        value.get('checks',{}).get(key) is True for key in ('driver_exit_zero','full_duration','contiguous_sequences','raw_manifest_verified','cleanup_recovered'))

def verified_failed_recovery(case):
    value=optional(case/'recovery-failure-assessment.json')
    return value.get('valid_main_observation') is True and value.get('recovery_observed_failed') is True and all(
        value.get('checks',{}).get(key) is True for key in ('driver_exit_zero','full_duration','contiguous_sequences','raw_manifest_verified','cleanup_complete'))

def verified_preparation_failure(case):
    value=optional(case/'preparation-failure-assessment.json')
    return value.get('main_observation_available') is False and value.get('preparation_observed_failed') is True and all(
        value.get('checks',{}).get(key) is True for key in ('no_main_launch','no_main_data','raw_evidence_preserved','cleanup_complete'))

def measurement_complete(case):
    return optional(case/'complete.json').get('ok') is True or verified_salvage(case) or verified_failed_recovery(case)

def cleanup_complete(case):
    return optional(case/'cleanup.json').get('ok') is True or optional(case/'cleanup-recovery.json').get('ok') is True

def ready(case):return measurement_complete(case) and cleanup_complete(case)

def settled(case):return ready(case) or (verified_preparation_failure(case) and cleanup_complete(case))

def unresolved_failure(case):return (case/'failure.json').exists() and not (verified_salvage(case) or verified_failed_recovery(case) or verified_preparation_failure(case))
