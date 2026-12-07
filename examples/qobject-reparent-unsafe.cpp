#include <QObject>

int main()
{
    auto* old = new QObject();
    auto* replacement = new QObject();
    auto* child = new QObject(old);
    auto* leaf = new QObject(child);
    auto* borrowed = leaf;
    child->setParent(replacement);
    delete old;
    borrowed->parent();
    delete replacement;
    borrowed->parent(); // Intentional UAF fixture. Analyze without running.
    return 0;
}
