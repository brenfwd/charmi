---------------------------- MODULE MCPoolScope ----------------------------
(* Small models of PoolScope.tla; each MCPoolScope_*.cfg picks one.      *)
EXTENDS PoolScope

NestAndFork == <<"nest", "fork">>
AllKinds == <<"nest", "fork", "leaf">>
NoTasks == <<>>
==========================================================================
