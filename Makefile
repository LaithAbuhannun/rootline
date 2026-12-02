.PHONY: up down test bench

up:      ## build the lab and start everything (needs root)
	bash lab/start_all.sh

down:    ## stop everything and remove the lab
	bash lab/down.sh

test:    ## unit tests for the diagnosis rules
	python3 -m pytest -q tests

bench:   ## break the lab 30 times and score the diagnosis
	python3 bench.py --rounds 5
