EXTENSION = quantum_db
MODULE_big = quantum_db
OBJS = quantum_db.o
DATA = sql/quantum_db--0.1.0.sql sql/quantum_db--0.1.1.sql sql/quantum_db--0.1.0--0.1.1.sql
REGRESS = quantum_db

PG_CONFIG ?= pg_config
PGXS := $(shell $(PG_CONFIG) --pgxs)
include $(PGXS)
