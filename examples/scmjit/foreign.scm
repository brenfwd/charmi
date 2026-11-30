; display reaches the host through dlsym over the executable's own symbols;
; define-foreign loads a shared object with the Charmi ELF loader.
(display 42)
(define-foreign triple 1 "./libscm.so")
(define-foreign pick 1 "./libscm.so")
(define-foreign shout 1 "./libscm.so")
(triple 14)
(pick 4)
(shout 7)
(define (sum-triples n) (if (= n 0) 0 (+ (triple n) (sum-triples (- n 1)))))
(sum-triples 10)
