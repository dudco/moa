-- 0004_tuning.sql — 플래너 설정 (7단계 성능 측정 결과, TEST-24~26)
-- 실행: psql -U moa_owner -d moa -v ON_ERROR_STOP=1 -f migrations/0004_tuning.sql  (DB 소유자 권한, 새 연결부터 적용)
--
-- random_page_cost 기본값 4는 회전 디스크 기준이다. 전표 21만 건(seed_perf)에서 기본값이면
-- 가계부 1(전표 2,680)의 목록·합계가 journal_line 전체를 Parallel Seq Scan 해 40~50ms가 걸렸다.
-- SSD·캐시 환경 값 1.1로 두면 uq_line_account 인덱스로 전표당 라인을 찾아 10ms 안쪽으로 줄어든다.
DO $$
BEGIN
    EXECUTE format('ALTER DATABASE %I SET random_page_cost = 1.1', current_database());
END $$;
