CFLAGS ?= -O2 -Wall -Wextra
wmbus-sx1261: wmbus_sx1261.c
	$(CC) $(CFLAGS) -o $@ $< -lgpiod
clean:
	rm -f wmbus-sx1261
.PHONY: clean
