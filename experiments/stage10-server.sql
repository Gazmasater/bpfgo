-- Server body time, excluding wire transit, parse/plan and result serialization.
-- It is elapsed time, including pg_sleep, not CPU time. No extension/restart.
CREATE FUNCTION bpfgo_stage10_item(p_id integer, pause_seconds double precision)
RETURNS TABLE(id integer, name text, value integer, server_seconds double precision)
LANGUAGE plpgsql AS $body$
DECLARE
    started timestamptz;
    row_value items%ROWTYPE;
BEGIN
    IF pause_seconds < 0 OR pause_seconds > 0.3 THEN RAISE EXCEPTION 'delay out of range'; END IF;
    started := clock_timestamp();
    IF pause_seconds > 0 THEN PERFORM pg_sleep(pause_seconds); END IF;
    SELECT * INTO STRICT row_value FROM items i WHERE i.id=p_id;
    RETURN QUERY SELECT row_value.id, row_value.name, row_value.value,
                        extract(epoch FROM clock_timestamp()-started)::double precision;
END
$body$;
