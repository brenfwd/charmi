---- MODULE WsClose ----
\* The WebSocket close handshake over TCP: std/http/websocket.charmi `Session` (a close frame, received or sent, ends
\* the session at once: later input is ignored, `send` is a no-op) under pkg/web/src/sockets.charmi (`next`, `flush`,
\* `close`) and the server closing the socket when the handler returns (`serve_conn`'s `defer conn.close()`).
\* TCP: closing a socket with unread received bytes sends RST, which drops what the peer has not read yet.
\* Linger = TRUE models a lingering close (read until the client's FIN, or a bound, before closing).
EXTENDS Naturals, Sequences

CONSTANTS DataFrames, Linger, ServerInitiates
VARIABLES sPhase,    \* "Open" | "Closed" (Session.phase)
          toClient,  \* frames in flight / unread at the client, in order: "data" | "close"
          toServer,  \* bytes the client sent that the server's kernel holds unread (frames)
          cSent,     \* data frames the client has sent
          cClosed,   \* the client sent its Close frame
          sock,      \* "open" | "fin" (server closed cleanly) | "rst"
          sawClose,  \* the client application read a Close frame
          sCloseSent \* the server wrote a Close frame
vars == <<sPhase, toClient, toServer, cSent, cClosed, sock, sawClose, sCloseSent>>

Init == /\ sPhase = "Open" /\ toClient = <<>> /\ toServer = <<>> /\ cSent = 0 /\ cClosed = FALSE
        /\ sock = "open" /\ sawClose = FALSE /\ sCloseSent = FALSE

\* The client app sends a data frame (until it has seen a Close) or its own Close frame.
CSend == /\ sock = "open" /\ ~sawClose /\ ~cClosed /\ cSent < DataFrames
         /\ cSent' = cSent + 1 /\ toServer' = Append(toServer, "data") /\ UNCHANGED <<sPhase, toClient, cClosed, sock, sawClose, sCloseSent>>
CClose == /\ sock = "open" /\ ~cClosed /\ ~sawClose /\ cClosed' = TRUE /\ toServer' = Append(toServer, "close")
          /\ UNCHANGED <<sPhase, toClient, cSent, sock, sawClose, sCloseSent>>
\* The client reads the next frame; a Close frame ends its sending.
CRead == /\ toClient # <<>> /\ toClient' = Tail(toClient)
         /\ sawClose' = (sawClose \/ Head(toClient) = "close")
         /\ UNCHANGED <<sPhase, toServer, cSent, cClosed, sock, sCloseSent>>

\* The handler closes the socket (`Socket.close`): a Close frame goes out, the session is Closed.
SInitClose == /\ ServerInitiates /\ sPhase = "Open" /\ sock = "open"
              /\ sPhase' = "Closed" /\ toClient' = Append(toClient, "close") /\ sCloseSent' = TRUE
              /\ UNCHANGED <<toServer, cSent, cClosed, sock, sawClose>>
\* `next`: read a frame from the kernel into the session.  Open: data is handed to the handler (a reply may go out),
\* a Close is echoed and ends the session.  Closed: nothing reads the socket any more.
SRead == /\ sPhase = "Open" /\ sock = "open" /\ toServer # <<>>
         /\ toServer' = Tail(toServer)
         /\ IF Head(toServer) = "close"
            THEN /\ sPhase' = "Closed" /\ toClient' = Append(toClient, "close") /\ sCloseSent' = TRUE
            ELSE UNCHANGED <<sPhase, toClient, sCloseSent>>
         /\ UNCHANGED <<cSent, cClosed, sock, sawClose>>
\* The handler returned (the session is Closed): the connection is closed.  Unread bytes in the kernel -> RST:
\* what the client has not read is dropped.  With Linger the server first reads everything the client sent.
SCloseSock == /\ sPhase = "Closed" /\ sock = "open"
              /\ (~Linger \/ (toServer = <<>> /\ (cClosed \/ sawClose \/ cSent = DataFrames)))
              /\ \/ /\ toServer = <<>> /\ sock' = "fin" /\ UNCHANGED toClient
                 \/ /\ toServer # <<>> /\ sock' = "rst" /\ toClient' = <<>>
              /\ UNCHANGED <<sPhase, toServer, cSent, cClosed, sawClose, sCloseSent>>
\* Lingering close: read and drop what the client sends.
SDrain == /\ Linger /\ sPhase = "Closed" /\ sock = "open" /\ toServer # <<>> /\ toServer' = Tail(toServer)
          /\ UNCHANGED <<sPhase, toClient, cSent, cClosed, sock, sawClose, sCloseSent>>

Done == /\ sock # "open" /\ toClient = <<>> /\ UNCHANGED vars
Next == CSend \/ CClose \/ CRead \/ SInitClose \/ SRead \/ SCloseSock \/ SDrain \/ Done
Spec == Init /\ [][Next]_vars /\ WF_vars(CRead) /\ WF_vars(SRead) /\ WF_vars(SCloseSock) /\ WF_vars(SDrain)

\* A Close the server wrote reaches the client application (its status code is not lost to a reset).
CloseDelivered == sCloseSent ~> sawClose
====
