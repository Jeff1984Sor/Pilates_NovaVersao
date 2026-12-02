"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeCheck, Check, Loader2, MapPinCheck, UserPlus, X } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { Pill } from "@/components/mayacorp/status-badge";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import type { CheckinTotalpass, ListaCheckins, StatusCheckin } from "@/lib/tipos-integracoes";

import { LinhasEsqueleto, Secao, Vazio } from "./blocos";

const CHAVE = ["painel", "checkins-totalpass"];

const STATUS: Record<StatusCheckin, { rotulo: string; tom: "warning" | "success" | "neutral" | "danger" }> = {
  pendente: { rotulo: "Aguardando validação", tom: "warning" },
  validado: { rotulo: "Validado", tom: "success" },
  expirado: { rotulo: "Expirado", tom: "neutral" },
  ignorado: { rotulo: "Ignorado", tom: "neutral" },
  erro: { rotulo: "Não validado", tom: "danger" },
};

function hora(iso: string) {
  return new Date(iso).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
}

function iniciais(nome: string) {
  const p = nome.trim().split(/\s+/);
  return ((p[0]?.[0] ?? "") + (p.length > 1 ? p[p.length - 1][0] : "")).toUpperCase();
}

/** Check-ins do TotalPass de hoje: a recepção valida aqui. Aparece só quando o TotalPass está configurado. */
export function CheckinsTotalpass() {
  const { pode } = useAuth();
  const qc = useQueryClient();
  const liberado = pode("aulas.ver");
  const q = useQuery({
    queryKey: CHAVE,
    queryFn: () => api.get<ListaCheckins>("/integracoes/totalpass/checkins"),
    enabled: liberado,
    refetchInterval: 20_000, // o aluno está na porta: atualiza rápido
    refetchOnWindowFocus: true,
    retry: false,
  });
  const atualizar = (c: CheckinTotalpass) => {
    qc.setQueryData<ListaCheckins>(CHAVE, (l) =>
      l ? { ...l, itens: l.itens.map((i) => (i.id === c.id ? c : i)), pendentes: l.itens.filter((i) => (i.id === c.id ? c : i).status === "pendente").length } : l,
    );
  };
  const validar = useMutation({
    mutationFn: (id: number) => api.post<CheckinTotalpass>(`/integracoes/totalpass/checkins/${id}/validar`),
    onSuccess: (c) => {
      toast.success(`Check-in de ${c.nome} validado no TotalPass`);
      atualizar(c);
    },
    onError: () => qc.invalidateQueries({ queryKey: CHAVE }),
  });
  const ignorar = useMutation({
    mutationFn: (id: number) => api.post<CheckinTotalpass>(`/integracoes/totalpass/checkins/${id}/ignorar`),
    onSuccess: atualizar,
  });

  if (!liberado || q.isError || (q.data && !q.data.configurado)) return null;
  const r = q.data;

  return (
    <Secao
      titulo="Check-ins TotalPass de hoje"
      descricao="Quando o aluno faz check-in no app do TotalPass, ele aparece aqui para a recepção validar."
      className="mb-6"
      acao={
        r && r.pendentes > 0 ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-warning/15 px-2.5 py-1 text-xs font-semibold text-warning-ink">
            <span className="relative flex size-2">
              <span className="absolute inline-flex size-full animate-ping rounded-full bg-warning opacity-70" />
              <span className="relative inline-flex size-2 rounded-full bg-warning" />
            </span>
            {r.pendentes} aguardando
          </span>
        ) : (
          <MapPinCheck className="size-5 text-muted-foreground" />
        )
      }
    >
      {!r ? (
        <LinhasEsqueleto n={2} />
      ) : r.itens.length === 0 ? (
        <Vazio icone={MapPinCheck} texto="Nenhum check-in hoje" dica="Os check-ins feitos no app do TotalPass aparecem aqui na hora." />
      ) : (
        <ul className="divide-y">
          {r.itens.map((c) => {
            const st = STATUS[c.status];
            const ocupado = (validar.isPending && validar.variables === c.id) || (ignorar.isPending && ignorar.variables === c.id);
            return (
              <li key={c.id} className={cn("flex flex-col gap-3 py-3 sm:flex-row sm:items-center", c.status === "pendente" && "-mx-2 rounded-lg bg-warning/5 px-2")}>
                <div className="flex min-w-0 flex-1 items-center gap-3">
                  <span className="grid size-10 shrink-0 place-items-center rounded-full bg-brand/10 text-sm font-semibold text-navy dark:text-brand">
                    {iniciais(c.nome)}
                  </span>
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {c.aluno_id ? (
                        <Link href={`/alunos/${c.aluno_id}`} className="truncate text-sm font-medium hover:underline">
                          {c.nome}
                        </Link>
                      ) : (
                        <span className="truncate text-sm font-medium">{c.nome}</span>
                      )}
                      {c.pre_cadastro && (
                        <Pill tom="info">
                          <UserPlus className="size-3" /> Pré-cadastro
                        </Pill>
                      )}
                    </div>
                    <p className="truncate text-xs text-muted-foreground">
                      <span className="num">{hora(c.iniciado_em)}</span>
                      {c.plano && ` · plano ${c.plano}`}
                      {c.documento_mascarado && ` · CPF ${c.documento_mascarado}`}
                      {c.status === "pendente" && c.expira_em && ` · válido até ${hora(c.expira_em)}`}
                      {c.status === "validado" && c.validado_por && ` · por ${c.validado_por}`}
                    </p>
                    {c.erro && c.status !== "validado" && <p className="text-xs text-danger-ink">{c.erro}</p>}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2 sm:justify-end">
                  {c.status === "pendente" && pode("aulas.operar") ? (
                    <>
                      {c.pre_cadastro && c.aluno_id && (
                        <Button size="sm" variant="outline" render={<Link href={`/alunos/${c.aluno_id}`} />}>
                          <UserPlus /> Completar cadastro
                        </Button>
                      )}
                      <Button size="sm" variant="ghost" aria-label="Ignorar check-in" disabled={ocupado} onClick={() => ignorar.mutate(c.id)}>
                        <X />
                      </Button>
                      <Button size="sm" disabled={ocupado} onClick={() => validar.mutate(c.id)}>
                        {ocupado ? <Loader2 className="animate-spin" /> : <Check />} Validar
                      </Button>
                    </>
                  ) : (
                    <Pill tom={st.tom}>
                      {c.status === "validado" && <BadgeCheck className="size-3" />} {st.rotulo}
                    </Pill>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </Secao>
  );
}
