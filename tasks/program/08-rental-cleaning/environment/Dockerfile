ARG MARKETGAME_RUNTIME=marketgamebench-runtime:1.0.0
FROM ${MARKETGAME_RUNTIME} AS market
COPY private/ /opt/marketing-task/
COPY public/ /usr/local/share/marketing-task/public/
COPY instruction.md /usr/local/share/marketing-task/instruction.md
RUN chmod 0700 /opt/marketing-task /var/lib/marketing-task \
    && chmod -R a=rX /usr/local/share/marketing-task \
    && install -d -o root -g root -m 0755 /usr/local/share/marketing-task/live/history \
    && install -d -o root -g root -m 0700 /var/lib/marketing-task/interactive
WORKDIR /workspace
USER buyer

USER root
RUN install -d -o root -g root -m 0700 /tests
COPY --chmod=0444 delivery.md /usr/local/share/marketing-task/delivery.md
USER buyer
