#include <QObject>

int main()
{
    auto* old = new QObject();
    auto* child = new QObject(old);
    auto* leaf = new QObject(child);
    auto* borrowed = leaf;
    child->setParent(nullptr);
    delete old;
    borrowed->parent();
    delete child;
    return 0;
}
