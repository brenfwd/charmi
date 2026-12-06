---------------------------- MODULE MCChannel ----------------------------
(* Small models of Channel.tla; each MCChannel_*.cfg picks one.           *)
EXTENDS Channel

OneChanTwoSenders == [c \in {1} |-> {1, 2}]
OneChanOneReceiver == [c \in {1} |-> {3}]
OneChanThreeSenders == [c \in {1} |-> {1, 2, 5}]
OneChanFourSenders == [c \in {1} |-> {1, 2, 5, 6}]
TwoChansTwoSendersEach == [c \in {1, 2} |-> IF c = 1 THEN {1, 2} ELSE {5, 6}]
OneChanTwoReceivers == [c \in {1} |-> {3, 4}]
TwoChansOneSenderEach == [c \in {1, 2} |-> {c}]
TwoChansReceiverOnFirst == [c \in {1, 2} |-> IF c = 1 THEN {3} ELSE {}]
==========================================================================
