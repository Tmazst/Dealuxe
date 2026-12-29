-- SZL minor units. Apply once with Treasury disabled.
CREATE TABLE platform_treasury (
	id INTEGER NOT NULL,
	status VARCHAR(16) NOT NULL,
	available BIGINT NOT NULL,
	reserved BIGINT NOT NULL,
	version INTEGER NOT NULL,
	PRIMARY KEY (id),
	CHECK (id = 1 AND available >= 0 AND reserved >= 0)
) ENGINE=InnoDB;

CREATE TABLE treasury_orders (
	ref VARCHAR(40) NOT NULL,
	kind VARCHAR(20) NOT NULL,
	maker INTEGER NOT NULL,
	checker INTEGER,
	status VARCHAR(20) NOT NULL,
	cents BIGINT NOT NULL,
	reason VARCHAR(180) NOT NULL,
	details JSON NOT NULL,
	gateway VARCHAR(255),
	tournament_id INTEGER,
	created DATETIME NOT NULL,
	version INTEGER NOT NULL,
	PRIMARY KEY (ref),
	FOREIGN KEY(maker) REFERENCES users (id),
	FOREIGN KEY(checker) REFERENCES users (id),
	UNIQUE (gateway),
	UNIQUE (tournament_id),
	FOREIGN KEY(tournament_id) REFERENCES tournaments (id)
) ENGINE=InnoDB;

CREATE TABLE treasury_movements (
	id INTEGER NOT NULL AUTO_INCREMENT,
	ref VARCHAR(64) NOT NULL,
	order_ref VARCHAR(40) NOT NULL,
	source VARCHAR(64) NOT NULL,
	destination VARCHAR(64) NOT NULL,
	category VARCHAR(40) NOT NULL,
	cents BIGINT NOT NULL,
	currency VARCHAR(3) NOT NULL,
	status VARCHAR(16) NOT NULL,
	admin_id INTEGER,
	gateway VARCHAR(255),
	available_before BIGINT NOT NULL,
	available_after BIGINT NOT NULL,
	reserved_before BIGINT NOT NULL,
	reserved_after BIGINT NOT NULL,
	reason VARCHAR(180) NOT NULL,
	created DATETIME NOT NULL,
	PRIMARY KEY (id),
	CHECK (cents > 0),
	UNIQUE (ref),
	FOREIGN KEY(order_ref) REFERENCES treasury_orders (ref),
	FOREIGN KEY(admin_id) REFERENCES users (id),
	UNIQUE (gateway)
) ENGINE=InnoDB;

INSERT INTO platform_treasury (id,status,available,reserved,version) VALUES (1,'active',0,0,1);
CREATE TRIGGER treasury_no_update BEFORE UPDATE ON treasury_movements FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Treasury ledger is append-only';
CREATE TRIGGER treasury_no_delete BEFORE DELETE ON treasury_movements FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Treasury ledger is append-only';
